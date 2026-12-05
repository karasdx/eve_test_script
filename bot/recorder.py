"""Keep the last few minutes of one game window in memory and save them as a
video when asked (e.g. when the ship is killed).

Frames are stored as JPEG in a ring buffer, so memory stays fixed: roughly
(window size x RECORD_SCALE) per frame x RECORD_FPS x 60 x RECORD_MINUTES.
Each bot has its own recorder thread; capturing at 1-2 fps costs little CPU.
"""
import threading
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np


class Recorder(threading.Thread):
    def __init__(self, window, name, out_dir, minutes=10, fps=2, scale=0.5, quality=70, log=print):
        super().__init__(name=f"rec-{name}", daemon=True)
        self.window = window
        self.label = name
        self.out_dir = Path(out_dir)
        self.fps = fps
        self.scale = scale
        self.quality = quality
        self.log = log
        self.frames = deque(maxlen=max(1, int(minutes * 60 * fps)))
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    # ---- capture ------------------------------------------------------
    def run(self):
        import mss
        sct = mss.mss()                     # one per thread (mss is not thread-safe)
        gap = 1.0 / self.fps
        while not self._stop.is_set():
            t = time.time()
            try:
                w = self.window
                shot = np.asarray(sct.grab({"left": w.left, "top": w.top,
                                            "width": w.width, "height": w.height}))[:, :, :3]
                if self.scale != 1:
                    shot = cv2.resize(shot, None, fx=self.scale, fy=self.scale,
                                      interpolation=cv2.INTER_AREA)
                ok, jpg = cv2.imencode(".jpg", shot, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
                if ok:
                    with self._lock:
                        self.frames.append((t, jpg))
            except Exception:               # window moved/minimised for a moment
                pass
            self._stop.wait(max(0.0, gap - (time.time() - t)))

    def memory_mb(self):
        with self._lock:
            return sum(j.nbytes for _, j in self.frames) / 1e6

    # ---- save ---------------------------------------------------------
    def save(self, reason="", after=5):
        """Write the buffer to recordings/<name>_<date>_<time>.mp4 in the
        background. Keeps recording `after` seconds more first, so the end
        (explosion, pod) is in the video too. Returns the file path."""
        path = self.out_dir / f"{self.label}_{time.strftime('%Y%m%d_%H%M%S')}.mp4"

        def write():
            time.sleep(after)
            with self._lock:
                frames = list(self.frames)
            if not frames:
                self.log(f"recording: nothing captured, no video saved", self.label)
                return
            self.out_dir.mkdir(parents=True, exist_ok=True)
            first = cv2.imdecode(frames[0][1], cv2.IMREAD_COLOR)
            h, w = first.shape[:2]
            out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), self.fps, (w, h))
            for t, jpg in frames:
                img = cv2.imdecode(jpg, cv2.IMREAD_COLOR)
                if img.shape[:2] != (h, w):
                    img = cv2.resize(img, (w, h))
                stamp = time.strftime("%H:%M:%S", time.localtime(t))
                cv2.putText(img, stamp, (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3)
                cv2.putText(img, stamp, (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
                out.write(img)
            out.release()
            minutes = (frames[-1][0] - frames[0][0]) / 60
            self.log(f"recording saved ({minutes:.1f} min{', ' + reason if reason else ''}): {path}",
                     self.label)

        threading.Thread(target=write, daemon=True).start()
        return path
