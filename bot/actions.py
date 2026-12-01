"""Game actions built from vision + controls. Each is one clear step.

All mouse/keyboard use goes through self.input(), which takes the shared
InputLock and focuses this bot's client first - so several bots can run at
once without their clicks and keys getting mixed up.

Multi-step operations (fleeing, changing site) run inside self.operation():
other accounts wait until the whole operation is finished, except one that
is fleeing from a hostile, which always goes first.
"""
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .input_lock import SITE, URGENT, InputLock
from .window import FocusError, focus, is_active

DEBUG_DIR = Path(__file__).resolve().parent.parent / "debug"    # screenshots saved when something is not found

_print_lock = threading.Lock()


def beep(ms=200):
    try:
        import winsound
        winsound.Beep(1000, ms)
    except ImportError:
        sys.stdout.write("\a")
        sys.stdout.flush()


def log(msg, name=""):
    prefix = f"[{name}] " if name else ""
    with _print_lock:
        print(time.strftime("[%H:%M:%S]"), prefix + msg, flush=True)


class Actions:
    def __init__(self, screen, controls, keys, timing, lock=None, name="", danger=(),
                 safe_stations=("safe_station",), warp_digits=None, warp_digits_min=0.90,
                 stop_on_danger=()):
        self.screen = screen
        self.ctl = controls
        self.keys = keys
        self.t = timing
        self.lock = lock or InputLock()
        self.name = name
        self.danger = list(danger)      # templates that mean "run" (config.DANGER)
        self.last_danger = None         # name of the last danger template seen
        self.stop_on_danger = list(stop_on_danger)  # dread / black list: dock and end
        self.safe_stations = list(safe_stations)  # dockable structure templates
        self.home = None                # the one found in this system's overview
        self.warp_digits = warp_digits  # slice of the "Warp to" picture with the "30"
        self.warp_digits_min = warp_digits_min
        self.priority = 0

    def log(self, msg):
        log(msg, self.name)

    # ---- input gate ---------------------------------------------------
    @contextmanager
    def input(self):
        """Exclusive use of mouse + keyboard, with this client focused."""
        with self.lock.hold(self.priority):
            if not focus(self.screen.window):
                raise FocusError(f"could not focus {self.screen.window.title}")
            yield

    @contextmanager
    def operation(self, level):
        """Run a multi-step operation start to finish: other accounts don't get
        the mouse/keyboard until it ends, unless their need is more urgent
        (SITE = changing site, URGENT = fleeing; see input_lock.py)."""
        old, self.priority = self.priority, max(self.priority, level)
        try:
            with self.lock.session(level):
                yield
        finally:
            self.priority = old

    def retry(self, step, tries=3):
        """Run one input step; if the client couldn't be focused, try again
        instead of abandoning a half-finished operation."""
        for i in range(1, tries + 1):
            try:
                return step()
            except FocusError as e:
                if i == tries:
                    raise
                self.log(f"{e} - retrying ({i}/{tries})")
                time.sleep(1)

    # ---- helpers ------------------------------------------------------
    def key(self, action):
        """Send a hotkey by name from config.KEYS."""
        with self.input():
            self.ctl.hotkey(*self.keys[action])

    def keys_each(self, action):
        with self.input():
            self.ctl.press_each(*self.keys[action])

    def press_on_own_client(self, *keys):
        """Inside self.input(): press keys one at a time, checking before each
        one that THIS character's client is still in front. If something else
        took focus, switch back to this character first, then press."""
        for k in keys:
            if not is_active(self.screen.window):
                self.log(f"client lost focus before {k.upper()} - switching back")
                if not focus(self.screen.window):
                    raise FocusError(f"could not focus {self.screen.window.title}")
            self.ctl.hotkey(k)

    def click(self, match, button="left", modifier=None):
        with self.input():
            self.ctl.click(*match.center, button=button, modifier=modifier)

    def find_fresh(self, name):
        """Take a new screenshot and look for one template."""
        return self.screen.grab().find(name)

    # ---- danger -------------------------------------------------------
    def spot_danger(self, s):
        """Danger match on screenshot s (or None); remembers which one it was."""
        hit = s.find_any(self.danger) if self.danger else None
        if hit and hit.name not in self.stop_on_danger:
            # a hostile icon came first in the order - is a dread / black-listed
            # name ALSO there? then that one decides (dock and end the script)
            worse = s.find_any([n for n in self.danger if n in self.stop_on_danger])
            hit = worse or hit
        if hit:
            self.last_danger = hit.name
        return hit

    def danger_on_screen(self):
        return self.spot_danger(self.screen.grab())

    def watch(self, seconds):
        """Wait, checking for danger the whole time. Returns the danger match
        (and stops waiting at once) or None."""
        deadline = time.time() + seconds
        while True:
            hit = self.danger_on_screen()
            if hit or time.time() >= deadline:
                return hit
            time.sleep(min(self.t["danger_poll"], max(0.0, deadline - time.time())))

    def wait_for(self, name, seconds):
        """Poll until a template shows up, checking for danger first each time.
        Returns ('found', match), ('danger', match) or ('timeout', None)."""
        deadline = time.time() + seconds
        while True:
            s = self.screen.grab()
            hit = self.spot_danger(s)
            if hit:
                return "danger", hit
            m = s.find(name)
            if m:
                return "found", m
            if time.time() >= deadline:
                return "timeout", None
            time.sleep(self.t["danger_poll"])

    # ---- drones -------------------------------------------------------
    def recall_drones(self, attempts=3, already_pressed=False):
        """Shift+R, then wait for the header to read (0/5); press it again if
        the drones aren't back in time. Returns True once they are all home."""
        for i in range(1, attempts + 1):
            if i > 1 or not already_pressed:
                self.retry(lambda: self.key("recall_drones"))
            if self.wait_drones("home", self.t["recall_wait"]) == "home":
                return True
            self.log(f"drones not back after recall attempt {i}/{attempts}")
        return False

    def drones_state(self, s=None):
        """Read the "Drones in Space" header: 'out' = (5/5), 'home' = (0/5),
        None = neither visible. The two differ by one digit, so both are
        checked and the closer match wins."""
        s = s or self.screen.grab()
        out, home = s.find("drones_out"), s.find("drones_home")
        if out and (not home or out.score > home.score):
            return "out"
        return "home" if home else None

    def wait_drones(self, want, seconds, watch_danger=False):
        """Poll until drones_state() == want. Returns want, 'danger' or None."""
        deadline = time.time() + seconds
        while True:
            s = self.screen.grab()
            if watch_danger and self.spot_danger(s):
                return "danger"
            if self.drones_state(s) == want:
                return want
            if time.time() >= deadline:
                return None
            time.sleep(self.t["danger_poll"])

    def launch_drones(self, attempts=3, already_pressed=False):
        """Shift+F, then check the header reads (5/5) and press it again if
        not. Returns 'ok', 'danger' or 'failed'."""
        for i in range(1, attempts + 1):
            if i > 1 or not already_pressed:
                self.retry(lambda: self.key("launch_drones"))
            state = self.wait_drones("out", self.t["drones_launch"], watch_danger=True)
            if state:
                return "ok" if state == "out" else "danger"
            self.log(f"drones not out (5/5) after launch attempt {i}/{attempts}")
        return "failed"

    def lock_and_engage(self, match):
        """Ctrl+click, wait for the lock (watching local the whole time), send
        drones. Returns 'danger' at once if a hostile shows up, else 'ok'."""
        self.click(match, modifier=self.keys["lock_modifier"])
        if self.watch(self.t["lock_target"]):       # no input lock held while waiting
            return "danger"
        self.key("drones_engage")
        self.log(f"drones engaging {match.name}")
        return "ok"

    def bookmark(self):
        with self.input():                          # dialog must not lose focus
            self.ctl.hotkey(*self.keys["bookmark"])
            time.sleep(0.3)
            self.ctl.hotkey(*self.keys["confirm"])

    # ---- travel -------------------------------------------------------
    def wait_for_warp(self):
        """Keep checking the "warping" image: first wait for it to show up (the
        ship aligns before it enters warp), then until it is gone, then
        settle for after_warp seconds. Returns (finished, danger seen meanwhile)."""
        danger = None
        started = False
        start_by = time.time() + self.t["warp_start"]
        deadline = time.time() + self.t["warp_timeout"]
        while time.time() < deadline:
            s = self.screen.grab()
            danger = danger or self.spot_danger(s)
            if s.find("warping"):
                started = True
            elif started:
                self.log("out of warp")
                break
            elif time.time() >= start_by:
                self.log("never saw the warp start - carrying on")
                break
            time.sleep(self.t["warp_poll"])
        else:
            self.log("warp did not finish in time")
            return False, danger
        hit = self.watch(self.t["after_warp"])
        return True, danger or hit

    def is_docked(self):
        return self.find_fresh("undock") is not None

    def find_home(self):
        """Look in the overview for a structure we can dock at and remember it.
        Returns its template name, or None if none is visible."""
        found = self.screen.grab().find_all(self.safe_stations)
        if not found:
            self.home = None
            return None
        self.home = max(found, key=lambda m: m.score).name
        return self.home

    def find_station(self):
        """The structure to dock at: the remembered one first, then the others."""
        s = self.screen.grab()
        order = ([self.home] if self.home else []) + [n for n in self.safe_stations if n != self.home]
        for name in order:
            m = s.find(name)
            if m:
                if self.home and name != self.home:
                    self.log(f"{self.home} not in overview - docking at {name} instead")
                return m
        return None

    def dock_at_safe_station(self, recall=True):
        """Align to the safe station and recall drones at the same time, wait
        until the drones are home (0/5), then warp + dock. Confirms we really
        are docked (undock button visible), pressing dock again if needed."""
        station = self.find_station()
        if not station:
            self.log("no dockable structure found in overview!")
            if recall:
                self.recall_drones()
            return False

        def start():
            with self.input():                      # one burst: select, ALIGN first, prop, recall
                self.ctl.click(*station.center)
                self.ctl.hotkey(*self.keys["approach"])
                self.ctl.hotkey(*self.keys["prop_module"])
                if recall:
                    self.ctl.hotkey(*self.keys["recall_drones"])
        self.retry(start)
        self.log("aligning to safe station" + (", recalling drones" if recall else ""))

        if recall and not self.recall_drones(already_pressed=True):
            self.log("drones not back (0/5) - warping to station anyway")

        deadline = time.time() + self.t["dock_timeout"]
        while time.time() < deadline:
            self.retry(lambda: self.key("dock"))
            for _ in range(int(self.t["dock_retry"])):
                time.sleep(1)
                if self.is_docked():
                    self.log("docked")
                    return True
        self.log("still not docked - giving up on this attempt")
        return False

    def undock(self):
        """Undock, wait, stop, wait, tank on (F2 F3) - no drones (they launch
        at the site).
        Returns 'ok', 'danger' or 'failed'."""
        button = self.find_fresh("undock")
        if not button:
            self.log("undock button not found")
            return "failed"
        self.retry(lambda: self.click(button))
        self.log("undocking")
        if self.watch(self.t["after_undock"]):
            return "danger"

        self.retry(lambda: self.key("stop_ship"))
        if self.watch(self.t["before_modules"]):
            return "danger"

        # F2 + F3 in one burst - no other character in between - and before
        # each key the client is checked; if it lost focus we switch back first
        pressed = []

        def modules():
            with self.input():
                for k in self.keys["tank_modules"]:
                    if k not in pressed:            # never press a module twice (F2/F3 toggle)
                        self.press_on_own_client(k)
                        pressed.append(k)
        self.retry(modules)
        return "ok"

    def flee(self, stay_seconds):
        """Recall drones and dock - ahead of everything else, and nobody else
        gets routine input until we are docked. Then stay docked a while.
        Returns True once docked and the wait is over."""
        with self.operation(URGENT):
            docked = self.dock_at_safe_station()
            if not docked:                          # one more go before giving up
                docked = self.dock_at_safe_station(recall=self.drones_state() != "home")
        if docked:
            self.log(f"docked, waiting {stay_seconds}s")
            time.sleep(stay_seconds)
        return docked

    def undock_to_site(self):
        """Undock and, if no enemies, warp straight to a new site - one operation.
        Returns 'no_undock' or the result of change_site()."""
        with self.operation(SITE):
            result = self.undock()
            if result == "failed":
                return "no_undock"
            if result == "danger" or self.danger_on_screen():
                return "danger"
            return self.change_site(recall=False)

    def change_site(self, recall=True):
        """The whole site change as ONE operation: recall drones, warp, land,
        orbit, launch drones (checked). Other accounts only get routine input
        once it is finished. Danger is checked throughout.
        recall=False: drones are already in the bay (just undocked).

        Returns 'ok', 'danger', 'no_site', 'no_menu', 'no_orbit' or 'no_drones'.
        On 'no_menu' the drones are launched (no further warp attempts);
        on 'no_site' they are relaunched if they were out."""
        def step():                                 # pause between the steps of a site change
            time.sleep(self.t["step_wait"])

        with self.operation(SITE):
            if recall:
                home = self.recall_drones()         # waits for (0/5)
                if self.watch(0 if home else self.t["drones_return"]):
                    return "danger"
                step()

            site = self.find_fresh("rat_site")
            if not site:
                if recall:
                    self.launch_drones()
                return "no_site"

            # right-click menu -> "Warp to" in one burst, so nothing can close the menu
            def warp():
                with self.input():
                    self.ctl.click(*site.center, button="right")
                    # look right away, then keep looking until menu_open has passed
                    # (only in the menu that just opened next to the site)
                    sx, sy = site.center
                    box = (sx, sy, 450, 500)
                    end = time.time() + self.t["menu_open"]
                    first, best = None, None
                    while True:
                        s = self.screen.grab()
                        if first is None:       # screenshot right after the right-click
                            first = s.bgr.copy()
                        item = s.find("warp_to", near=box)
                        if item or time.time() >= end:
                            break
                        b = s.find("warp_to", threshold=0, near=box)
                        if b and (best is None or b.score > best.score):
                            best = b
                        time.sleep(0.1)
                    if not item:
                        b = s.find("warp_to", threshold=0, near=box)
                        if b and (best is None or b.score > best.score):
                            best = b
                        s.bgr = first           # save the one taken right after the right-click
                        shot = s.save_around(DEBUG_DIR / f"warp_menu_{time.strftime('%H%M%S')}.png", *box)
                        self.log(f'"Warp to 30 km" not in the menu (best {best.score if best else 0:.2f}, '
                                 f'needed {self.screen.templates["warp_to"].threshold:.2f}) - saved {shot}')
                    if item and self.warp_digits:
                        digits = s.part_score(item, *self.warp_digits)
                        if digits < self.warp_digits_min:
                            self.log(f'menu line looks like "Warp to" ({item.score:.2f}) but not 30 km '
                                     f'(number {digits:.2f}) - not clicking')
                            item = None
                    if item:
                        self.log(f'"Warp to 30 km" found ({item.score:.2f}) - clicking it')
                        step()
                        self.ctl.click(*item.center)
                    return item is not None
            step()
            if not self.retry(warp):
                # menu missing: right-click the site ONE more time, then give up
                self.log('"Warp to" not found - right-clicking the site once more')
                step()
                site = self.find_fresh("rat_site") or site
                if not self.retry(warp):
                    # still no "Warp to": fight here
                    self.log("still no warp - launching drones here")
                    self.launch_drones()
                    return "no_menu"
            self.log("warping to new site")

            _, seen = self.wait_for_warp()          # landed + after_warp seconds
            if seen:
                return "danger"                     # landed - now run

            # landing: the overview can take a moment to show the orbit point
            state, orbit = self.wait_for("orbit_point", self.t["orbit_wait"])
            if state == "danger":
                return "danger"
            if state == "timeout":
                return "no_orbit"

            def arrive():                           # one burst, no other client in between
                with self.input():
                    self.ctl.click(*orbit.center)
                    step()
                    self.ctl.hotkey(*self.keys["orbit"])
                    step()
                    self.ctl.hotkey(*self.keys["prop_module"])
                    step()
                    self.ctl.hotkey(*self.keys["launch_drones"])
            step()
            self.retry(arrive)

            result = self.launch_drones(already_pressed=True)
            if result != "ok":
                return "danger" if result == "danger" else "no_drones"

            result = self.check_orbit()
            if result != "ok":
                return result
            self.log("arrived: orbiting, drones out")
            return "ok"

    def check_orbit(self):
        """Make sure the HUD says "Orbiting". If not, click the orbit point and
        press orbit again - as many times as it takes. Gives up only when the
        orbit point can't be found any more (or danger shows up).
        Returns 'ok', 'danger' or 'no_orbit' (= orbit point not found)."""
        attempt = 0
        while True:
            state, _ = self.wait_for("orbiting", self.t["orbit_check"])
            if state != "timeout":
                return "ok" if state == "found" else "danger"
            point = self.find_fresh("orbit_point")
            if not point:
                self.log("not orbiting and the orbit point is gone")
                return "no_orbit"
            attempt += 1
            self.log(f"not orbiting - orbit again (try {attempt})")

            def orbit():                            # orbit only: F1 would toggle prop off
                with self.input():
                    self.ctl.click(*point.center)
                    self.ctl.hotkey(*self.keys["orbit"])
            self.retry(orbit)
