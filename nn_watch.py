#!/usr/bin/env python3
"""Host side push-to-talk key watcher for nerd-dictation (X11 / Cinnamon).

Hold the key (default Menu) to talk; release to stop. In hands-free mode (switched
on from the Cinnamon applet) a press toggles dictation instead; the server decides,
this script only reports key down / up.

The key press is captured with an X11 passive key grab (python-xlib). Applications
never receive the press, so no context menu pops up, and the keymap is never
touched: no xmodmap, nothing to restore, no stuck modifier or lock state. The X
server drops the grab by itself if this process dies for any reason.

A passive grab normally redirects the WHOLE keyboard to the grabber while the key
is held, which would swallow the dictated text. So the grab is taken in sync mode
and released the moment the press arrives (events typed in between are queued by
the server and delivered to the app in order). Release is detected by polling the
key state, and applications may see a stray Menu key-release, which they ignore.

Requires: python-xlib  (sudo apt install python3-xlib)

Usage:
  nn_watch.py            run the watcher
  nn_watch.py --debug    also print every key event seen
  nn_watch.py --observe  no grab, only watch via `xinput` (the key still reaches apps)
  nn_watch.py --send CMD talk to the container directly (on, off, down, up, status,
                          ping, handsfree on|off|toggle)

Environment:
  NN_SOCKET, NN_KEYCODES (default 135 = Menu alone), NN_REMAP_KEY,
  NN_RELEASE_DELAY (0.3 s grace after release so trailing words are caught)

NN_KEYCODES can hold modifiers: Shift+135, Control+Menu, Control+Shift+135. Only that
exact combination starts dictation, so Shift, Ctrl and Alt keep working for everything else.
The modifiers are not needed to keep talking: once started, only the main key has to stay held.
"""
import argparse
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

SOCKET = os.environ.get("NN_SOCKET") or os.path.join(
    os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "nerd-natter", "control.sock")
# What you press to talk. Examples:  135   Shift+135   Control+Shift+135   Alt+Menu
# A number is a keycode (see nn-ctl capture-key). Shift, Control (or Ctrl), Alt and Super are
# the modifiers. Several plain keys, like 135,108, mean "hold all of them together".
MODIFIER_BITS = {"shift": 1, "control": 4, "ctrl": 4, "alt": 8, "super": 64, "win": 64, "meta": 64}
MODIFIER_NAMES = (("Control", 4), ("Alt", 8), ("Shift", 1), ("Super", 64))
KEY_ALIASES = {"menu": 135}


def parse_keys(spec):
    """"Shift+135" -> ({135}, 1). Plain keycodes with no modifier give a mask of None, which
    means the key works with any modifiers held (the way it always did)."""
    keys, mask = set(), 0
    for part in re.split(r"[+,]", spec or ""):
        part = part.strip().lower()
        if not part:
            continue
        if part in MODIFIER_BITS:
            mask |= MODIFIER_BITS[part]
        elif part in KEY_ALIASES:
            keys.add(KEY_ALIASES[part])
        elif part.isdigit() and int(part) > 0:
            keys.add(int(part))
        else:
            raise ValueError(f"I do not understand '{part}' in the key setting '{spec}'. Use a key "
                             "number, with Shift, Control, Alt or Super in front, like Shift+135.")
    if not keys:
        raise ValueError(f"the key setting '{spec}' has no key in it, only modifiers")
    return keys, (mask or None)


def describe_keys(keys, mask):
    names = [n for n, bit in MODIFIER_NAMES if mask and mask & bit]
    return "+".join(names + [str(k) for k in sorted(keys)])


try:
    KEYS, KEY_MASK = parse_keys(os.environ.get("NN_KEYCODES", "135"))
except ValueError as e:
    sys.exit(f"nn_watch: {e}")
RELEASE_DELAY = float(os.environ.get("NN_RELEASE_DELAY", "0.3"))

EVENT_RE = re.compile(r"EVENT type \d+ \((\w+)\)")
DETAIL_RE = re.compile(r"\s*detail:\s*(\d+)")


def send(cmd):
    # down/up can legitimately take seconds: the server waits for nerd-dictation to flush
    # the last words and stop (or to start recording) before it answers.
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(25)
            s.connect(SOCKET)
            s.sendall((cmd + "\n").encode())
            return s.makefile().readline().strip()
    except OSError as e:
        return f"ERR {e}"


class Chord:
    """Tracks the keys and sends on/off with a short release grace.

    The grace also absorbs X11 autorepeat, which arrives as release+press pairs.
    """

    def __init__(self, debug=False):
        self.debug = debug
        self.down = set()
        self.active = False
        self.token = None
        self.lock = threading.Lock()

    def report(self, what, reply):
        if self.debug or reply.startswith("ERR"):
            print(f"{what}: {reply}", file=sys.stderr, flush=True)

    def key(self, code, pressed):
        if code not in KEYS:
            if self.debug:
                print(f"key {code} {'down' if pressed else 'up'}", file=sys.stderr, flush=True)
            return
        if self.debug and pressed and not self.active:
            print(f"key {code} down", file=sys.stderr, flush=True)
        with self.lock:
            if pressed:
                self.down.add(code)
            else:
                self.down.discard(code)
            want = self.down == KEYS
            if want:
                if self.token is not None:
                    self.token = None  # re-pressed during grace, still on
                elif not self.active:
                    self.active = True
                    self.report("down", send("down"))
            elif self.active and self.token is None:
                tok = object()
                self.token = tok
                t = threading.Timer(RELEASE_DELAY, self._release, args=(tok,))
                t.daemon = True
                t.start()

    def _release(self, tok):
        with self.lock:
            if self.token is not tok:
                return
            self.token = None
            self.active = False
            if self.debug:
                print("key up (confirmed)", file=sys.stderr, flush=True)
            self.report("up", send("up"))

    def force_off(self):
        with self.lock:
            self.token = None
            self.active = False
        send("off")


REMAP = os.environ.get("NN_REMAP_KEY", "").strip()   # e.g. F13; empty = leave the key alone
F_KEYSYMS = {f"F{n}": 0xffbe + n - 1 for n in range(1, 36)}   # XK_F1 is 0xffbe


class KeyRemap:
    """While the watcher runs, make the push-to-talk key send another key (F13 by default).

    The grab hides the key press from other programs, but the release still reaches the focused
    window, and some of them react to it: Menu opens a context menu in VS Code, for example.
    F13 does nothing anywhere. The original key is put back when the watcher stops, and the
    change is re-applied if something else resets the keyboard map (a layout switch, a hotplug).
    """

    def __init__(self, display, keycodes, name, fresh=None):
        self.d = display
        self.fresh = fresh      # makes a new connection (used when stopping)
        self.keycodes = sorted(keycodes)
        self.keysym = F_KEYSYMS.get(name.upper(), 0)
        self.original = {}
        if not self.keysym:
            print(f"nn_watch: unknown key name '{name}' for NN_REMAP_KEY, leaving the key alone",
                  file=sys.stderr, flush=True)

    def apply(self):
        if not self.keysym:
            return
        for k in self.keycodes:
            current = list(self.d.get_keyboard_mapping(k, 1)[0])
            if current and current[0] == self.keysym:
                continue                       # already ours (this also stops a change/notify loop)
            self.original[k] = current
            self.d.change_keyboard_mapping(k, [[self.keysym] + [0] * (len(current) - 1)])
        self.d.sync()

    def restore(self):
        # Runs from a signal handler while the main thread may be waiting on self.d (and holding
        # its lock), so use a connection of its own. Giving the key back must never hang.
        try:
            d = self.d if self.fresh is None else self.fresh()
            for k, original in self.original.items():
                if list(d.get_keyboard_mapping(k, 1)[0])[:1] == [self.keysym]:
                    d.change_keyboard_mapping(k, [original])
            d.sync()
        except Exception:
            pass
        self.original = {}


_remap = None


def run_grab(chord):
    """Passive grab: apps never see the press, typing is unaffected. The keymap is only
    touched when NN_REMAP_KEY is set (see KeyRemap)."""
    try:
        from Xlib import X, display, error
    except ImportError:
        sys.exit("missing python-xlib (sudo apt install python3-xlib)")
    import queue

    global _remap
    d = display.Display()
    root = d.screen().root
    if REMAP:
        _remap = KeyRemap(d, KEYS, REMAP, fresh=display.Display)
        _remap.apply()
    errors = []
    for k in sorted(KEYS):
        # Sync keyboard mode: while the grab is active the server queues other keys
        # instead of delivering them to us, so nothing is lost before we ungrab.
        # No modifiers in the setting: the key works whatever else is held. With modifiers the
        # grab is exact, and repeated for Caps Lock and Num Lock, which would otherwise hide it.
        masks = [X.AnyModifier] if KEY_MASK is None else [KEY_MASK | extra for extra in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask)]
        for m in masks:
            err = error.CatchError(error.BadAccess)
            root.grab_key(k, m, True, X.GrabModeAsync, X.GrabModeSync, onerror=err)
            errors.append((k, err))
    d.sync()
    bad = sorted({k for k, e in errors if e.get_error()})
    if bad:
        sys.exit(f"could not grab keycode(s) {bad}: another program already grabbed them")

    events = queue.Queue()
    held = threading.Event()

    def worker():  # talks to the container; never blocks the X loop
        while True:
            code, pressed = events.get()
            chord.key(code, pressed)

    def poller():  # key state polling: a release is not delivered once we ungrab
        pd = display.Display()  # separate connection, python-xlib is not thread safe
        while True:
            held.wait()
            time.sleep(0.025)
            km = pd.query_keymap()
            for k in sorted(KEYS):
                if not km[k // 8] & (1 << (k % 8)):
                    events.put((k, False))
            if not any(km[k // 8] & (1 << (k % 8)) for k in KEYS):
                held.clear()

    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()

    while True:
        ev = d.next_event()
        if ev.type == X.KeyPress:
            d.ungrab_keyboard(X.CurrentTime)  # hand the keyboard back immediately
            d.flush()
            events.put((ev.detail, True))
            held.set()
        elif ev.type == X.KeyRelease:
            events.put((ev.detail, False))
        elif ev.type == X.MappingNotify and _remap and ev.request == X.MappingKeyboard:
            d.refresh_keyboard_mapping(ev)
            _remap.apply()                  # something reset the keyboard map: put our change back


MODIFIER_KEYCODES = {37, 105, 50, 62, 64, 108, 133, 134, 66, 77}   # Ctrl Shift Alt Super Caps NumLock
ESCAPE_KEYCODE = 9


def capture_key(timeout=20.0):
    """Wait for one key press and print its keycode (used by the applet's Choose key button).

    The whole keyboard is grabbed for the moment, so the press reaches only this program
    whatever window has focus, and no other grab (even the push-to-talk one) gets in the way.
    Exit status: 0 key printed, 1 cancelled with Escape or timed out, 2 cannot grab.
    """
    try:
        from Xlib import X, display
    except ImportError:
        sys.exit("missing python-xlib (sudo apt install python3-xlib)")
    d = display.Display()
    root = d.screen().root
    if root.grab_keyboard(True, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime) != X.GrabSuccess:
        print("could not take the keyboard (another program is holding it)", file=sys.stderr)
        return 2
    end = time.monotonic() + timeout
    shifts = {50: 1, 62: 1, 37: 4, 105: 4, 64: 8, 108: 8, 133: 64, 134: 64}
    held_mods = 0
    try:
        while time.monotonic() < end:
            if not d.pending_events():
                select.select([d.fileno()], [], [], 0.1)
                continue
            ev = d.next_event()
            if ev.type == X.KeyRelease and ev.detail in shifts:
                held_mods &= ~shifts[ev.detail]
                continue
            if ev.type != X.KeyPress:
                continue
            if ev.detail == ESCAPE_KEYCODE:
                return 1
            if ev.detail in shifts:
                held_mods |= shifts[ev.detail]   # Shift, Control, Alt or Super: wait for the key itself
                continue
            if ev.detail in MODIFIER_KEYCODES:
                continue                         # Caps Lock, Num Lock: not useful on their own
            print(describe_keys({ev.detail}, held_mods or None), flush=True)
            return 0
        return 1
    finally:
        d.ungrab_keyboard(X.CurrentTime)
        d.flush()
        d.close()


def process(lines, chord):
    """Feed lines of `xinput test-xi2 --root` output to the chord (--observe mode)."""
    kind = None
    for line in lines:
        m = EVENT_RE.search(line)
        if m:
            kind = m.group(1)
            continue
        m = DETAIL_RE.match(line)
        if m and kind in ("RawKeyPress", "RawKeyRelease"):
            chord.key(int(m.group(1)), kind == "RawKeyPress")
            kind = None


def run_observe(chord):
    for tool in ("xinput", "stdbuf"):
        if not shutil.which(tool):
            sys.exit(f"missing {tool} (sudo apt install xinput coreutils)")
    proc = subprocess.Popen(["stdbuf", "-oL", "xinput", "test-xi2", "--root"],
                            stdout=subprocess.PIPE, text=True)
    signal.signal(signal.SIGTERM, lambda *_: proc.terminate())
    process(proc.stdout, chord)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--send", metavar="CMD", help="send on/off/status/ping and exit")
    ap.add_argument("--capture-key", action="store_true", help="print the keycode of the next key pressed")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--observe", action="store_true", help="watch via xinput without grabbing the key")
    args = ap.parse_args()

    if args.capture_key:
        sys.exit(capture_key())

    if args.send:
        reply = send(args.send)
        print(reply)
        sys.exit(0 if reply.startswith("OK") else 1)

    chord = Chord(debug=args.debug)

    def cleanup(*_):
        chord.force_off()
        if _remap:
            _remap.restore()
        os._exit(0)  # the X server releases the grab when we disconnect

    signal.signal(signal.SIGTERM, cleanup)
    signal.signal(signal.SIGINT, cleanup)
    mode = "observe" if args.observe else "grab"
    print(f"nn_watch: keys {describe_keys(KEYS, KEY_MASK)} ({mode}) -> {SOCKET}", file=sys.stderr, flush=True)
    (run_observe if args.observe else run_grab)(chord)
    cleanup()


if __name__ == "__main__":
    main()
