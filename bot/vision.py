"""Screen capture and template matching.

Resource savings compared with the old scripts:
  * mss captures only the game window and is much faster than pyautogui.screenshot
  * one capture per tick is shared by every search (no repeated screenshots)
  * grayscale matching for templates that don't need colour (~3x less work)
  * optional search regions per template (config.TEMPLATES)
  * searches stop at the first hit when checking a list (find_any)
  * templates are loaded and validated once at start-up
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


COLOUR_TOLERANCE = 45      # colour templates: max difference of the average B/G/R


@dataclass
class Template:
    name: str
    bgr: np.ndarray
    gray: np.ndarray
    threshold: float
    colour: bool
    region: tuple | None
    variants: list = None       # extra (bgr, gray) copies at other sizes

    def shapes(self):
        yield self.bgr, self.gray
        for v in self.variants or ():
            yield v

    @property
    def size(self):
        h, w = self.gray.shape[:2]
        return w, h


@dataclass
class Match:
    name: str
    x: int          # top-left, absolute screen coordinates
    y: int
    w: int
    h: int
    score: float

    @property
    def center(self):
        return self.x + self.w // 2, self.y + self.h // 2


def load_templates(image_dir, specs, ui_scale=100, images_scale=100,
                   multi_size=None):
    """Load every template, sized for the game's UI scaling.

    ui_scale     : the client's UI scaling in %, e.g. 100 / 125 / 150
    images_scale : the UI scaling the pictures in image_dir were taken at
    A picture in image_dir/<ui_scale>/ (e.g. images/125/drone.png) is used
    as-is; otherwise the normal picture is resized by ui_scale / images_scale.
    multi_size   : {name: size factors} - pictures also searched at those sizes
                   (a 1-pixel size difference ruins a tiny icon or a line of text).
    """
    factor = ui_scale / images_scale
    own_dir = image_dir / str(ui_scale)
    templates = {}
    missing = []
    for name, (filename, threshold, colour, region, *extra) in specs.items():
        as_is = bool(extra and extra[0])    # 5th field True: picture already at UI_SCALE
        own = own_dir / filename
        if as_is:
            path, f = image_dir / filename, 1.0
        else:
            path, f = (own, 1.0) if own.exists() else (image_dir / filename, factor)
        bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if bgr is None:           # cv2.imread fails silently - check it here
            missing.append(str(path))
            continue
        if f != 1.0:
            h, w = bgr.shape[:2]
            bgr = cv2.resize(bgr, (max(1, round(w * f)), max(1, round(h * f))),
                             interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        variants = []
        if multi_size and name in multi_size:
            h, w = bgr.shape[:2]
            seen = {(w, h)}
            for k in multi_size[name]:
                size = (max(1, round(w * k)), max(1, round(h * k)))
                if size in seen:
                    continue
                seen.add(size)
                v = cv2.resize(bgr, size, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
                variants.append((v, cv2.cvtColor(v, cv2.COLOR_BGR2GRAY)))
        templates[name] = Template(name, bgr, gray, threshold, colour, region, variants)
    if missing:
        raise SystemExit("Missing template images:\n  " + "\n  ".join(missing))
    return templates


class Screen:
    """Holds the latest capture of one game window and searches it."""

    def __init__(self, window, templates):
        self.window = window
        self.templates = templates
        self._sct = None
        self.bgr = None
        self._gray = None
        self.left = self.top = 0

    # ---- capture ------------------------------------------------------
    def grab(self):
        w = self.window
        self.left, self.top = w.left, w.top
        box = {"left": w.left, "top": w.top, "width": w.width, "height": w.height}
        self.bgr = self._capture(box)
        self._gray = None
        return self

    def _capture(self, box):
        try:
            if self._sct is None:
                import mss
                self._sct = mss.mss()
            shot = np.asarray(self._sct.grab(box))          # BGRA
            return cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)
        except ImportError:
            import pyautogui
            shot = pyautogui.screenshot(region=(box["left"], box["top"],
                                                box["width"], box["height"]))
            return cv2.cvtColor(np.asarray(shot), cv2.COLOR_RGB2BGR)

    @property
    def gray(self):
        if self._gray is None:
            self._gray = cv2.cvtColor(self.bgr, cv2.COLOR_BGR2GRAY)
        return self._gray

    # ---- search -------------------------------------------------------
    def find(self, name, threshold=None, near=None):
        """Best match for one template, or None.
        near=(x, y, rx, ry): only search within rx/ry pixels of screen point x, y."""
        t = self.templates[name]
        img = self.bgr if t.colour else self.gray

        ox = oy = 0
        if near:
            H, W = img.shape[:2]
            x, y, rx, ry = near
            cx, cy = int(x - self.left), int(y - self.top)
            ox, oy = max(0, cx - rx), max(0, cy - ry)
            img = img[oy:min(H, cy + ry), ox:min(W, cx + rx)]
        elif t.region:
            H, W = img.shape[:2]
            x0, y0, x1, y1 = t.region
            ox, oy = int(x0 * W), int(y0 * H)
            img = img[oy:int(y1 * H), ox:int(x1 * W)]

        best = None
        for pbgr, pgray in t.shapes():
            pat = pbgr if t.colour else pgray
            th, tw = pat.shape[:2]
            if img.shape[0] < th or img.shape[1] < tw:
                continue
            result = cv2.matchTemplate(img, pat, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(result)
            if best is None or score > best[0]:
                best = (score, x, y, tw, th, pat)
        if best is None:
            return None
        score, x, y, tw, th, pat = best
        if score < (t.threshold if threshold is None else threshold):
            return None
        if t.colour and threshold != -1:
            # the match ignores the overall hue (purple looks like red) - check it
            found = img[y:y + th, x:x + tw].reshape(-1, 3).mean(axis=0)
            if np.abs(found - pat.reshape(-1, 3).mean(axis=0)).max() > COLOUR_TOLERANCE:
                return None
        return Match(name, self.left + ox + x, self.top + oy + y, tw, th, float(score))

    def part_score(self, match, x0, x1):
        """How well one slice of the template (x0..x1 = fractions of its width,
        e.g. the digits of "30 km") matches the screen at an existing match."""
        t = self.templates[match.name]
        sizes = [g for _, g in t.shapes() if (g.shape[1], g.shape[0]) == (match.w, match.h)]
        if not sizes:
            return 0.0
        pat = sizes[0]
        a, b = int(x0 * pat.shape[1]), int(round(x1 * pat.shape[1]))
        if b - a < 2:
            return 0.0
        x, y = match.x - self.left, match.y - self.top
        found = self.gray[y:y + match.h, x + a:x + b]
        if found.shape != pat[:, a:b].shape:
            return 0.0
        return float(cv2.matchTemplate(found, pat[:, a:b], cv2.TM_CCOEFF_NORMED).max())

    def save_around(self, path, x, y, rx, ry):
        """Save the part of the last screenshot around screen point x, y."""
        H, W = self.bgr.shape[:2]
        cx, cy = int(x - self.left), int(y - self.top)
        crop = self.bgr[max(0, cy - ry):min(H, cy + ry), max(0, cx - rx):min(W, cx + rx)]
        path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(path), crop)
        return path

    def find_any(self, names):
        """First template in the list that is on screen (priority order)."""
        for name in names:
            m = self.find(name)
            if m:
                return m
        return None

    def find_all(self, names):
        return [m for m in (self.find(n) for n in names) if m]

    def visible(self, name):
        return self.find(name) is not None
