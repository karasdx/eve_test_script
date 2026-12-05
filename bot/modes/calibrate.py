"""Print where each icon is on screen, as a region you can paste into config.py.

Open the windows you care about (local, overview, drones, a rat site) so the
icons are visible, then run:  python main.py calibrate --profile surt
It also sweeps UI scalings (60-160 %) to find which one fits the pictures best.
"""
from ..vision import load_templates


def _score_all(screen, cfg, scale):
    screen.templates = load_templates(cfg.IMAGE_DIR, cfg.TEMPLATES, scale, cfg.IMAGES_UI_SCALE,
                                      cfg.MULTI_SIZE, cfg.OPTIONAL_TEMPLATES)
    scores = {}
    for name, t in screen.templates.items():
        m = screen.find(name, threshold=-1)
        scores[name] = (m.score if m else 0.0, t.threshold)
    found = sum(sc >= th for sc, th in scores.values())
    top = sorted((sc for sc, _ in scores.values()), reverse=True)[:5]
    return found, sum(top) / len(top), scores


def detect_scale(screen, cfg, lo=60, hi=160, step=5):
    """Sweep UI scalings from lo% to hi% against the current screen, recommend
    the best one, and show how well every picture matches at that scaling."""
    screen.grab()
    original = screen.templates
    print("UI scaling test (needs some icons on screen: local, overview, drones...)")
    try:
        results = []
        for scale in range(lo, hi + 1, step):
            found, avg, _ = _score_all(screen, cfg, scale)
            results.append((found, avg, scale))
            print(f"  {scale:3d}%: {found:2d} icons found, best scores avg {avg:.2f}")
        found, avg, best = max(results)
        # refine around the best value in 1% steps
        for scale in range(best - step + 1, best + step):
            f, a, _ = _score_all(screen, cfg, scale)
            if (f, a) > (found, avg):
                found, avg, best = f, a, scale
        _, _, scores = _score_all(screen, cfg, best)
    finally:
        screen.templates = original

    if found == 0:
        print("  no icons recognised at any scaling - open local / overview / drones and retry")
        print()
        return cfg.UI_SCALE
    print()
    print(f"  best: {best}%  ({found} icons found)")
    print("  " + ("-> UI_SCALE in config.py is right" if best == cfg.UI_SCALE
                  else f"-> set UI_SCALE = {best} in config.py (it is {cfg.UI_SCALE} now)"))
    print()
    print(f"  every picture at {best}% (score / needed):")
    for name, (sc, th) in sorted(scores.items(), key=lambda kv: kv[1][0], reverse=True):
        mark = "ok " if sc >= th else "-- "
        print(f"    {mark}{name:16s} {sc:.2f} / {th:.2f}")
    print("  '--' = not on screen now, OR the picture doesn't fit at this scaling.")
    print("  If an icon IS on screen but shows '--', take a new screenshot of it at")
    print(f"  your scaling and save it in images/{best}/ with the same file name.")
    print()
    return best


def calibrate(screen, templates, pad=0.08):
    screen.grab()
    H, W = screen.bgr.shape[:2]
    print(f"window {W}x{H}\n")
    for name in templates:
        m = screen.find(name, threshold=templates[name].threshold)
        if not m:
            print(f"{name:15s} not visible now")
            continue
        x0 = max(0.0, (m.x - screen.left) / W - pad)
        y0 = max(0.0, (m.y - screen.top) / H - pad)
        x1 = min(1.0, (m.x - screen.left + m.w) / W + pad)
        y1 = min(1.0, (m.y - screen.top + m.h) / H + pad)
        print(f"{name:15s} score {m.score:.2f}  region ({x0:.2f}, {y0:.2f}, {x1:.2f}, {y1:.2f})")
    print("\nTip: widen a region to cover the whole list/panel the icon can move in "
          "(e.g. the full height of local or the overview).")
