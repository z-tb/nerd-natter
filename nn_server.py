#!/usr/bin/env python3
"""Nerd Natter control server for nerd-dictation. Runs INSIDE the container.

Listens on a TCP port (published to 127.0.0.1 only on the host). One command
per connection, except `watch`, which stays open and streams state changes.

Commands:
  down / up        key press / release, as sent by nn_watch.py. PTT mode:
                   down starts dictation, up stops it. Hands-free mode:
                   down toggles dictation, up is ignored.
  on / off         explicit start / stop, whatever the mode
  handsfree on|off|toggle   switch hands-free mode (ends dictation in progress)
  status           "OK <idle|active> <hold|handsfree>"
  watch            stream "state <idle|active> <0|1>" lines (1 = hands-free),
                   the current state first, then every change, plus "ping"
                   keepalives. Used by the Cinnamon applet.
  ping

Just before the mic opens a "starting <0|1>" line is sent and the server pauses
NN_BEEP_LEAD seconds (default 0.35, 0 disables) so the watcher's start beep is
over before recording begins; otherwise the microphone hears the beep.

A state line is sent only after the transition really completed: "active" means
nerd-dictation is recording (the mic is hot), "idle" means it has flushed its last
words and stopped.

How suspend and resume are done (default mode): nerd-dictation is started once
with --suspend-on-start so the Vosk model stays loaded. `nerd-dictation suspend`
and `resume` only send signals and return at once, so this server sends the
signals itself and then WAITS until the process really is stopped (state T in
/proc) or really recording again (a parec child exists). Without the waiting a
quick release and press can desynchronise it from nerd-dictation, and a slow
flush of the last words gets typed after the next key press.

nerd-dictation itself is run from a patched temporary copy (the diff files in the
patches folder, applied at start-up; your checkout is never modified):
  - suspend happens at a safe point in its main loop instead of inside the signal
    handler, where it could interrupt typing and leave stale text state behind
  - partial results are not typed (no typing and deleting while you speak, which
    shows as flicker); finished sentences are typed as soon as Vosk finalises
    them, and whatever is left when you release the key is typed then
A diff that does not fit (a different nerd-dictation version) is skipped and a warning is
logged. `python3 nn_server.py --check-patches` tries them without starting anything.

Environment:
  ND_SCRIPT, ND_COOKIE, ND_BEGIN_ARGS, NN_MODE, ND_DELAY_EXIT
  NN_SOCKET             control socket path (default: <state folder>/control.sock). There is no
                        network port: the container can run with --network none
  NN_TMP                folder for the patched copy of nerd-dictation (/tmp/nn)
  NN_MAX_ON             safety: auto-stop held dictation after N s (300, 0 disables)
  NN_MAX_ON_HANDSFREE   same for hands-free dictation (1800, 0 disables)
  NN_PING               keepalive interval for `watch` in seconds (10)
  NN_LIVE=1             type partial results live again (flicker returns)
  NN_PATCH=0            run the original nerd-dictation unpatched
  NN_PATCH_DIR          folder with the *.patch files (the patches folder next to this file)
"""
import os
import queue
import re
import shlex
import signal
import socketserver
import subprocess
import sys
import threading
import time

ND = os.environ.get("ND_SCRIPT", "/home/appuser/nerd-dictation/nerd-dictation")
COOKIE = os.environ.get("ND_COOKIE", "/tmp/nerd-dictation.cookie")
BEGIN_ARGS = shlex.split(os.environ.get("ND_BEGIN_ARGS", ""))
MODE = os.environ.get("NN_MODE", "suspend")
DELAY_EXIT = os.environ.get("ND_DELAY_EXIT", "0.4")
MAX_ON = float(os.environ.get("NN_MAX_ON", "300"))
MAX_ON_HANDSFREE = float(os.environ.get("NN_MAX_ON_HANDSFREE", "1800"))
SOCKET = os.environ.get("NN_SOCKET") or os.path.join(
    os.environ.get("NN_STATE_DIR") or os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "nerd-natter"),
    "control.sock")
PATCH_DIR = os.environ.get("NN_TMP", "/tmp/nn")   # where the patched copy of nerd-dictation goes
PING = float(os.environ.get("NN_PING", "10"))
# The typing rules keep "capitals are on" in this file (they run in another process). It is
# removed whenever dictation stops, so capitals never carry over to the next time you talk.
CAPS_FILE = os.path.join(os.path.dirname(SOCKET), "caps")
LIVE = os.environ.get("NN_LIVE") == "1"
PATCH = os.environ.get("NN_PATCH", "1") != "0"

NOT_READY_WAIT = 3.0    # s to wait for a still loading nerd-dictation to reach "suspended"
SUSPEND_TIMEOUT = 15.0  # s, flushing the last words with a big model can take a while
RESUME_TIMEOUT = 5.0    # s for the recording process to come up
BEEP_LEAD = float(os.environ.get("NN_BEEP_LEAD", "0.35"))  # s the start beep gets before the mic opens
SETTLE = 0.05           # s after parec appears, before we call the mic hot


def log(msg):
    print(f"[nn] {msg}", flush=True)


# --- patches for nerd-dictation (diff files, applied to a temporary copy) ----------
PATCH_SRC = os.environ.get("NN_PATCH_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "patches"))
FINALS_FLAG = False   # set when the patched copy understands --finals-only


def apply_diff(src, diff):
    """Apply a unified diff (as written by diff -u or git diff) to text. Every hunk must
    match exactly; it may sit a few lines away from where the diff says. Raises ValueError
    when a hunk does not fit, so a different nerd-dictation version is skipped, never mangled."""
    lines = src.split("\n")
    hunks, cur = [], None
    rows = diff.split("\n")
    for n, raw in enumerate(rows):
        if raw == "" and cur is not None and n < len(rows) - 1:
            raw = " "                 # an empty line inside a hunk: editors strip the lone space
        if raw.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@", raw)
            if not m:
                raise ValueError("bad hunk header: " + raw)
            cur = {"hint": int(m.group(1)) - 1, "old": [], "new": []}
            hunks.append(cur)
        elif cur is not None and raw[:1] in (" ", "-", "+"):
            if raw[0] != "+":
                cur["old"].append(raw[1:])
            if raw[0] != "-":
                cur["new"].append(raw[1:])
        # anything else (file headers, "\\ No newline", the blank line at the end) is ignored
    if not hunks:
        raise ValueError("no hunks in the diff")
    shift = 0
    pos = 0
    for h in hunks:
        old, new = h["old"], h["new"]
        want = h["hint"] + shift
        found = [i for i in range(pos, len(lines) - len(old) + 1) if lines[i:i + len(old)] == old]
        if not found:
            raise ValueError("a piece of the diff does not match: " + (old[0].strip() if old else "?"))
        i = min(found, key=lambda x: abs(x - want))
        lines[i:i + len(old)] = new
        shift += len(new) - len(old) + (i - want)
        pos = i + len(new)
    return "\n".join(lines)


def apply_patches(src, patch_dir=None):
    """Returns (patched source, [(name, applied, reason)]), one entry per *.patch file in
    patch order. A patch that does not fit is skipped and the others still apply."""
    patch_dir = patch_dir or PATCH_SRC
    report = []
    try:
        names = sorted(n for n in os.listdir(patch_dir) if n.endswith(".patch"))
    except OSError as e:
        return src, [("(patch folder)", False, f"cannot read {patch_dir}: {e}")]
    for name in names:
        try:
            with open(os.path.join(patch_dir, name), encoding="utf-8") as fh:
                src = apply_diff(src, fh.read())
            report.append((name, True, ""))
        except (OSError, ValueError) as e:
            report.append((name, False, str(e)))
    return src, report


def prepare_nd():
    """Point ND at a patched temporary copy of nerd-dictation. Returns True if all patches applied."""
    global ND, FINALS_FLAG
    if not PATCH:
        log("patches disabled, running nerd-dictation as it is")
        return True
    try:
        with open(ND, encoding="utf-8") as fh:
            src = fh.read()
    except OSError as e:
        log(f"cannot read {ND} to patch it: {e}")
        return False
    patched, report = apply_patches(src)
    for name, ok, why in report:
        if not ok:
            log(f"WARNING patch skipped (a different nerd-dictation version?): {name}: {why}")
    if not any(ok for _, ok, _ in report):
        return False
    os.makedirs(PATCH_DIR, exist_ok=True)
    path = os.path.join(PATCH_DIR, "nerd-dictation")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(patched)
    os.chmod(path, 0o755)
    ND = path
    FINALS_FLAG = '"--finals-only"' in patched
    log("running patched copy: " + ", ".join(n for n, ok, _ in report if ok))
    return all(ok for _, ok, _ in report)


# --- /proc helpers ----------------------------------------------------------------
def proc_stat(pid):
    """(state, ppid) from /proc/<pid>/stat, or (None, None) when gone."""
    try:
        with open(f"/proc/{pid}/stat") as fh:
            data = fh.read()
    except OSError:
        return None, None
    rest = data[data.rindex(")") + 2:].split()
    return rest[0], int(rest[1])


def proc_state(pid):
    return proc_stat(pid)[0]


def has_parec(pid):
    """True when `pid` has a parec child, i.e. nerd-dictation is recording."""
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        state, ppid = proc_stat(entry)
        if ppid != pid or state in (None, "Z"):
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
        except OSError:
            continue
        if any(os.path.basename(a) == b"parec" for a in argv[:2]):
            return True
    return False


def wait_for(cond, timeout, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


class Controller:
    def __init__(self):
        self.lock = threading.Lock()  # serialises transitions
        self.active = False
        self.handsfree = False
        self.stopping = False
        self.child = None
        self.watchdog = None
        self.subs = set()
        self.subs_lock = threading.Lock()
        self.model_ready = MODE != "suspend"   # False until the speech model has loaded

    # --- state broadcast ---------------------------------------------------
    def state_line(self):
        return f"state {'active' if self.active else 'idle'} {1 if self.handsfree else 0}"

    def model_line(self):
        return f"model {'ready' if self.model_ready else 'loading'}"

    def watch_model(self):
        """Tell watchers when the speech model finishes loading (the panel icon shows a busy sign)."""
        while not self.stopping:
            try:
                pid = self.nd_pid()
                ready = proc_state(pid) == "T" or has_parec(pid)
            except RuntimeError:
                ready = False
            if ready != self.model_ready:
                with self.subs_lock:
                    self.model_ready = ready
                    line = self.model_line()
                    for q in self.subs:
                        q.put(line)
                log(f"speech model {'ready' if ready else 'loading'}")
            time.sleep(0.3)

    def announce_start(self):
        """Tell watchers the mic is about to open, and give their beep time to finish.

        The beep must not play into a hot mic: Vosk happily hears it as a stray "the".
        """
        with self.subs_lock:
            if not self.subs or BEEP_LEAD <= 0:
                return
            for q in self.subs:
                q.put(f"starting {1 if self.handsfree else 0}")
        time.sleep(BEEP_LEAD)

    def broadcast(self):
        with self.subs_lock:  # line built inside the lock so the last one sent is current
            line = self.state_line()
            for q in self.subs:
                q.put(line)

    def subscribe(self, q):
        with self.subs_lock:
            q.put(self.state_line())
            q.put(self.model_line())
            self.subs.add(q)

    def unsubscribe(self, q):
        with self.subs_lock:
            self.subs.discard(q)

    # --- nerd-dictation process --------------------------------------------
    def nd_env(self):
        return dict(os.environ)

    def nd(self, *args, timeout=15):
        """Run a nerd-dictation sub-command (restart mode: end)."""
        cmd = [sys.executable, ND, *args, "--cookie", COOKIE]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip() or f"exit {r.returncode}")

    def begin_cmd(self, *extra):
        finals = ["--finals-only"] if FINALS_FLAG and not LIVE else []
        return [sys.executable, ND, "begin", "--cookie", COOKIE, *finals, *extra, *BEGIN_ARGS]

    def supervise(self):
        """Suspend mode: keep one suspended nerd-dictation process alive."""
        while not self.stopping:
            try:
                os.remove(COOKIE)
            except FileNotFoundError:
                pass
            log("starting nerd-dictation (suspended, model loading)")
            self.child = subprocess.Popen(self.begin_cmd("--suspend-on-start"), env=self.nd_env())
            self.child.wait()
            changed = False
            with self.lock:
                if self.active:
                    self.active = False
                    changed = True
            if changed:
                self.broadcast()
            if self.stopping:
                break
            log("nerd-dictation exited, restarting in 2s")
            time.sleep(2)

    def nd_pid(self):
        if self.child is None or self.child.poll() is not None:
            raise RuntimeError("nerd-dictation is not running")
        return self.child.pid

    def resume_nd(self):
        """Wake the suspended process and return once it is recording again."""
        pid = self.nd_pid()
        if proc_state(pid) != "T" and not has_parec(pid):
            # still loading the model: wait briefly for it to park itself
            if not wait_for(lambda: proc_state(pid) == "T", NOT_READY_WAIT):
                raise RuntimeError("not ready, nerd-dictation is probably still loading the model")
        if proc_state(pid) == "T":
            os.kill(pid, signal.SIGCONT)
        if not wait_for(lambda: has_parec(pid), RESUME_TIMEOUT):
            raise RuntimeError("nerd-dictation did not start recording")
        time.sleep(SETTLE)

    def suspend_nd(self):
        """Ask the process to suspend and return once it has flushed and stopped."""
        pid = self.nd_pid()
        if proc_state(pid) != "T":
            os.kill(pid, signal.SIGUSR1)
            if not wait_for(lambda: proc_state(pid) == "T", SUSPEND_TIMEOUT):
                raise RuntimeError("nerd-dictation did not suspend in time")
        # it signals parec and stops without waiting for it: a recorder that is still exiting
        # must not be mistaken for a new one by the next resume, nor count as a hot mic
        wait_for(lambda: not has_parec(pid), 2.0)

    # --- dictation on/off ----------------------------------------------------
    def arm_watchdog(self):
        limit = MAX_ON_HANDSFREE if self.handsfree else MAX_ON
        if limit > 0:
            self.watchdog = threading.Timer(limit, self.off)
            self.watchdog.daemon = True
            self.watchdog.start()

    def on(self):
        with self.lock:
            if self.active:
                return "OK on"
            if MODE == "suspend":
                try:
                    pid = self.nd_pid()
                except RuntimeError:
                    pid = None
                if pid is None or (proc_state(pid) != "T" and not has_parec(pid)):
                    # still loading the model: say so instead of beeping and then failing
                    with self.subs_lock:
                        for q in self.subs:
                            q.put("loading")
                    log("key pressed while the model is still loading, ignored")
                    return "ERR model still loading"
            self.announce_start()
            t0 = time.monotonic()
            try:
                if MODE == "suspend":
                    self.resume_nd()
                else:
                    self.child = subprocess.Popen(self.begin_cmd("--delay-exit", DELAY_EXIT), env=self.nd_env())
            except Exception as e:
                log(f"on failed: {e}")
                return f"ERR {e}"
            self.active = True
            self.arm_watchdog()
            log(f"on, recording after {time.monotonic() - t0:.2f}s")
        self.broadcast()
        return "OK on"

    def off(self):
        with self.lock:
            if self.watchdog:
                self.watchdog.cancel()
                self.watchdog = None
            if not self.active:
                return "OK off"
            t0 = time.monotonic()
            self.active = False
            try:
                if MODE == "suspend":
                    self.suspend_nd()
                else:
                    self.nd("end")
            except Exception as e:
                log(f"off failed: {e}")
                self.clear_caps()
                self.broadcast()
                return f"ERR {e}"
            self.clear_caps()
            log(f"off, stopped after {time.monotonic() - t0:.2f}s")
        self.broadcast()
        return "OK off"

    # --- modes and key events ----------------------------------------------------
    def clear_caps(self):
        try:
            os.remove(CAPS_FILE)
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"could not remove the capitals file: {e}")

    def set_handsfree(self, value):
        if value is None:
            value = not self.handsfree
        if value != self.handsfree:
            self.off()  # a mode change always ends dictation in progress
            self.handsfree = value
            log(f"hands-free {'on' if value else 'off'}")
        self.broadcast()
        return f"OK handsfree {1 if self.handsfree else 0}"

    def down(self):
        if self.handsfree and self.active:
            return self.off()
        return self.on()

    def up(self):
        if self.handsfree:
            return "OK ignored"
        return self.off()

    def status(self):
        return f"OK {'active' if self.active else 'idle'} {'handsfree' if self.handsfree else 'hold'}"

    def shutdown(self):
        self.stopping = True
        try:
            self.off()
        except Exception:
            pass
        if self.child and self.child.poll() is None:
            if proc_state(self.child.pid) == "T":
                os.kill(self.child.pid, signal.SIGCONT)  # a stopped process ignores SIGTERM
            self.child.terminate()


ctl = Controller()


class Handler(socketserver.StreamRequestHandler):
    def reply(self, text):
        try:
            self.wfile.write((text + "\n").encode())
        except OSError:
            pass  # client already gone, nothing to tell it

    def watch(self):
        q = queue.Queue()
        ctl.subscribe(q)
        try:
            while True:
                try:
                    line = q.get(timeout=PING)
                except queue.Empty:
                    line = "ping"
                self.wfile.write((line + "\n").encode())
        except OSError:
            pass
        finally:
            ctl.unsubscribe(q)

    def handle(self):
        parts = self.rfile.readline(64).decode(errors="replace").strip().lower().split()
        cmd = parts[0] if parts else ""
        arg = parts[1] if len(parts) > 1 else ""
        if cmd == "watch":
            return self.watch()
        if cmd == "down":
            reply = ctl.down()
        elif cmd == "up":
            reply = ctl.up()
        elif cmd == "on":
            reply = ctl.on()
        elif cmd == "off":
            reply = ctl.off()
        elif cmd == "handsfree" and arg in ("on", "off", "toggle"):
            reply = ctl.set_handsfree({"on": True, "off": False, "toggle": None}[arg])
        elif cmd == "status":
            reply = ctl.status()
        elif cmd == "ping":
            reply = "OK pong"
        else:
            reply = "ERR unknown command"
        self.reply(reply)


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    if "--check-patches" in sys.argv:
        ok = prepare_nd()
        print("all patches apply, patched copy: " + ND if ok else "some patches did not apply (see above)")
        sys.exit(0 if ok else 1)
    prepare_nd()
    ctl.clear_caps()   # a leftover from a crash must not make the next dictation capitals
    # A file socket instead of a network port: nothing can reach it from outside this
    # computer, only your own user can open it, and the container needs no network at all.
    os.makedirs(os.path.dirname(SOCKET), mode=0o700, exist_ok=True)
    try:
        os.unlink(SOCKET)
    except FileNotFoundError:
        pass
    old_umask = os.umask(0o177)
    try:
        server = Server(SOCKET, Handler)
    finally:
        os.umask(old_umask)
    os.chmod(SOCKET, 0o600)

    def stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    if MODE == "suspend":
        threading.Thread(target=ctl.supervise, daemon=True).start()
        threading.Thread(target=ctl.watch_model, daemon=True).start()
    log(f"listening on {SOCKET}, mode={MODE}, partial results {'typed live' if LIVE else 'not typed'}")
    try:
        server.serve_forever()
    finally:
        ctl.shutdown()
        try:
            os.unlink(SOCKET)
        except OSError:
            pass


if __name__ == "__main__":
    main()
