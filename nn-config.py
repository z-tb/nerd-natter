"""nerd-dictation config: prose punctuation normally, shell symbols in a terminal.

Loaded through the nerd-dictation arguments (applet: Configure > Setup, or NN_ARGS in
config.env; the default already contains --config /home/appuser/nn-config.py). Keep
--numbers-as-digits there so "two" types 2 (good for commands).
"""
import re
import subprocess
import sys
import time

# Window classes treated as a terminal (lowercase). Check yours with:
#   xdotool getactivewindow getwindowclassname
TERMINALS = {
    "gnome-terminal-server", "gnome-terminal", "xterm", "tilix", "kitty",
    "alacritty", "xfce4-terminal", "konsole", "terminator", "urxvt", "st",
    "mate-terminal", "lxterminal", "qterminal", "foot", "wezterm", "wezterm-gui",
    "guake", "yakuake", "terminology", "sakura", "xvt", "uxterm", "rxvt", "ptyxis",
    "kgx", "cool-retro-term", "deepin-terminal", "hyper", "tabby", "x-terminal-emulator",
}
# Programs that are not terminals but contain one (VS Code's terminal panel, for example)
# cannot be told apart from the window. Say "command mode" to switch to command typing and
# "text mode" to go back, or "automatic mode" to follow the window again.
MODE_PHRASES = {
    "command mode": "shell",
    "shell mode": "shell",
    "text mode": "prose",
    "normal mode": "prose",
    "automatic mode": None,
    "auto mode": None,
}

# --- prose mode -----------------------------------------------------------
# Say "literal <phrase>" to type the words instead of the symbol.
PROSE = {
    "question mark": "?",
    "exclamation point": "!",
    "comma": ",",
    "period": ".",
    "colon": ":",
    "semicolon": ";",
    "tab key": "\t",      # a real Tab; plain "tab" stays a word
}

# --- shell mode -----------------------------------------------------------
# (spoken phrase, symbol, join)   join: "both" glues to the words on each side,
# "next" glues to the following word only, "prev" to the word before only,
# "none" leaves spacing alone.
# Longer phrases first so "leading slash" wins over "slash". Dashes: see DASHES.
SHELL = [
    ("double ampersand", "&&", "none"),
    ("double greater than", ">>", "none"),
    ("double less than", "<<", "none"),
    ("double pipe", "||", "none"),
    ("leading slash", "/", "next"),   # absolute path: "cat leading slash etc slash hosts"
    ("leading dot", ".", "next"),     # "ls dot git" -> "ls .git"
    ("slash", "/", "both"),
    ("backslash", "\\", "both"),
    ("dot", ".", "both"),
    ("tilde", "~", "next"),
    ("underscore", "_", "both"),
    ("equals", "=", "both"),
    ("dollar", "$", "next"),
    ("star", "*", "both"),
    ("pipe", "|", "none"),
    ("greater than", ">", "none"),
    ("less than", "<", "none"),
    ("semicolon", ";", "prev"),       # "ls semicolon ls" -> "ls; ls"
    ("open paren", "(", "next"),
    ("close paren", ")", "prev"),
    ("open bracket", "[", "next"),
    ("close bracket", "]", "prev"),
    ("open brace", "{", "next"),
    ("close brace", "}", "prev"),
    ("hash", "#", "next"),
    ("at sign", "@", "both"),
    ("ampersand", "&", "none"),
    ("colon", ":", "both"),
    ("comma", ",", "both"),
]

# Quotes come in pairs: the first one opens ("next" join), the second closes ("prev" join).
# 'echo quote hello world quote' -> echo "hello world"
QUOTES = [("single quote", "'"), ("double quote", '"'), ("quote", '"')]

# "minus 100" -> "-100", "double dash help" -> "--help": glued to the next word.
DASHES = [("double dash", "--"), ("double minus", "--"), ("minus", "-"), ("dash", "-")]

# Words Vosk tends to mishear in commands (what it typed -> what you meant). Matched as
# whole words after spoken letters are joined ("p w d" -> "pwd"). Add your own as you
# find them; this is the main way to teach it your vocabulary.
FIXES = {
    "tab": "\t",          # a real Tab key, for shell completion
    "pseudo": "sudo",
    "app get": "apt",
    "system ctl": "systemctl",
    "semi colon": "semicolon",
    "semi-colon": "semicolon",
    "system control": "systemctl",
    "journal control": "journalctl",
    "hail": "tail",
    "grab": "grep",
    "grip": "grep",
    "hope to": "pipe",
    "lashed": "slash",
    "flash": "slash",
    "logs slash": "log slash",
    "logs lashed": "log slash",
    "at sea": "etc",
    "his log": "syslog",
    "sis log": "syslog",
    "past wd": "passwd",
    "pass wd": "passwd",
    "fu": "foo",
}

# Words that Vosk splits that belong together with a hyphen, as in systemctl subcommands.
COMPOUNDS = [
    "daemon reload", "daemon reexec", "list units", "list unit files", "is active",
    "is enabled", "is failed", "reset failed",
]

# "slash" or "dot" that starts an argument is a leading one: "ls slash etc" -> "ls /etc",
# "ls dot git" -> "ls .git". That is the case right after a command, after a flag
# ("tail minus 100 slash var") or at the start of a phrase. Anywhere else it joins a path
# together: "etc slash hosts" -> "etc/hosts", "file dot txt" -> "file.txt".
# These words are followed by another command, so what comes next starts a command:
SEPARATORS = {"pipe", "ampersand", "semicolon", "sudo", "time", "xargs", "watch", "nohup", "env"}


_class_cache = {"at": 0.0, "value": "", "source": "", "warned": False}


def _clean(text):
    return "".join(ch for ch in text if ch.isprintable()).strip().lower()


def _class_with_xprop():
    """The same answer for an older xdotool: its window id, then the class from xprop."""
    try:
        wid = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=1).stdout.strip()
        if not wid:
            return "", ""
        out = subprocess.run(["xprop", "-id", wid, "WM_CLASS"], capture_output=True, text=True, timeout=1).stdout
        names = re.findall(r'"([^"]*)"', out)          # WM_CLASS(STRING) = "xterm", "XTerm"
        return (_clean(names[-1]) if names else ""), "xdotool and xprop"
    except Exception:
        return "", ""


def _valid_class(text):
    """A window class is a short word like xterm or gnome-terminal-server: never an error message."""
    return bool(re.fullmatch(r"[\w.+\- ]{1,64}", text)) and "xdotool" not in text


def _ask_window_system():
    """(class, where from, what went wrong) straight from the window system."""
    try:
        out = subprocess.run(["xdotool", "getactivewindow", "getwindowclassname"],
                             capture_output=True, text=True, timeout=1)
    except Exception as e:
        return "", "", str(e)
    value = _clean(out.stdout)
    why = ((out.stderr or "nothing").strip().splitlines() or ["nothing"])[0]
    if value:
        return value, "xdotool", ""
    if "nknown command" in out.stderr:        # an older xdotool without getwindowclassname
        value, source = _class_with_xprop()
        if value:
            return value, source, ""
    return "", "", why


def active_class():
    # Called for every recognition update, so don't start anything each time
    now = time.monotonic()
    if now - _class_cache["at"] < 0.5:
        return _class_cache["value"]
    value, source, why = "", "", ""
    # 1. What the panel applet reported. It runs on your desktop and writes the focused window's
    #    class to a file each time the focus changes. It is the same answer the coloured line shows,
    #    and a container cannot always see the desktop's windows properly.
    try:
        with open(_window_file()) as f:
            value = _clean(f.read())
        if _valid_class(value):
            source = "panel applet"
        else:
            value = ""
    except OSError:
        pass
    # 2. Otherwise ask the window system ourselves (no applet running, for example)
    if not value:
        value, source, why = _ask_window_system()
    if not value and not _class_cache["warned"]:
        _class_cache["warned"] = True
        log("could not read the focused window (%s) and the panel applet has not reported one. "
            "Terminals cannot be recognised until this works. Say \"command mode\" to "
            "switch by hand." % why)
    _class_cache.update(at=now, value=value, source=source if value else "")
    return value


def _default_forced():
    """The mode to start in (setting NN_DEFAULT_MODE: auto, command or text)."""
    import os
    return {"command": "shell", "text": "prose"}.get(os.environ.get("NN_DEFAULT_MODE", "auto").strip().lower())


_forced = _default_forced()   # "shell" or "prose" when chosen (by you or by default); None follows the window
_logged = {"key": None}


def _state_file():
    import os
    folder = os.environ.get("NN_STATE_DIR") or os.path.join(
        os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "nerd-natter")
    return os.path.join(folder, "mode")


def _write_file(path, text):
    """Replace a small file in one step, so nobody ever reads it half written (empty means
    "automatic", so a half written mode file could flip the mode for a moment)."""
    import os
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def _save_forced():
    # lets the panel icon show a mode you chose by voice; failing to write is harmless
    try:
        _write_file(_state_file(), ("%s voice" % _forced) if _forced else "")
    except OSError:
        pass


def _window_file():
    import os
    return os.path.join(os.path.dirname(_state_file()), "window")


def _read_state():
    """(mode, who chose it): who is "voice" or "default"; (None, None) follows the window."""
    try:
        with open(_state_file()) as f:
            parts = f.read().split()
    except OSError:
        return None, None
    return (parts[0], parts[1] if len(parts) > 1 else "voice") if parts else (None, None)


def _read_forced():
    return _read_state()[0]


def _follow_state_file():
    """The panel menu can change the mode while we run; it does that by writing the same file.
    A missing file means nobody has said anything yet, so what we have stays."""
    global _forced
    try:
        with open(_state_file()) as f:
            parts = f.read().split()
    except OSError:
        return
    mode = parts[0] if parts and parts[0] in ("shell", "prose") else None
    if mode != _forced:
        _forced = mode


def mode_for(window_class, forced, chosen_by="voice"):
    """("command" or "text", "voice", "default" or "auto") for a window class."""
    if forced:
        return ("command" if forced == "shell" else "text"), chosen_by
    return ("command" if (window_class or "").lower() in TERMINALS else "text"), "auto"


def log(message):
    # nerd-dictation's messages end up in the service log
    sys.stderr.write("[nn-config] %s\n" % message)
    sys.stderr.flush()


def current_mode():
    """"shell" (command typing) or "prose" (normal text)."""
    cls = active_class()
    mode = _forced or ("shell" if cls in TERMINALS else "prose")
    key = (cls, mode, _forced)
    if key != _logged["key"]:
        _logged["key"] = key
        why = ("chosen by voice or by your default setting" if _forced else "terminal window" if mode == "shell"
               else "not a known terminal" if cls else "focused window unknown")
        log('window class "%s"%s: %s mode (%s)' % (
            cls, " from the %s" % _class_cache["source"] if cls else "", "command" if mode == "shell" else "text", why))
    return mode


def protect(text, phrases):
    """"literal <phrase>" becomes a letterless token so no rule can touch it."""
    for i, words in enumerate(phrases):
        text = text.replace("literal " + words, "\0%d\0" % i)
    return text


def restore(text, phrases):
    for i, words in enumerate(phrases):
        text = text.replace("\0%d\0" % i, words)
    return text


def prose(text):
    phrases = list(PROSE)
    text = protect(text, phrases)
    for words, symbol in PROSE.items():
        text = re.sub(r"\s*\b" + words + r"\b", lambda m, s=symbol: s, text)
    return restore(text, phrases)


def join_letters(text):
    """Spoken letters become a word: "e t c" -> "etc". A single letter is left alone."""
    out, run = [], []

    def flush():
        if len(run) > 1:
            out.append("".join(run))
        else:
            out.extend(run)
        run.clear()

    for tok in text.split():
        if len(tok) == 1 and tok.isalpha():
            run.append(tok)
        else:
            flush()
            out.append(tok)
    flush()
    return " ".join(out)


def mark_leading(text):
    """"slash" / "dot" that start an argument become "leading slash" / "leading dot"."""
    out = []
    at_cmd = True      # the next word is a command
    prev_cmd = False   # the previous word was a command
    for tok in text.split():
        if tok in (CAPS_ON, CAPS_OFF):     # a capitals marker is not a word of the command
            out.append(tok)
            continue
        if tok in ("slash", "dot") and (not out or at_cmd or prev_cmd or out[-1].startswith("-")):
            tok = "leading " + tok
        out.append(tok)
        if tok in SEPARATORS:
            at_cmd, prev_cmd = True, False
        else:
            at_cmd, prev_cmd = False, at_cmd
    return " ".join(out)


def pair_quotes(text):
    for words, symbol in QUOTES:
        count = [0]

        def sub(m, symbol=symbol, count=count):
            count[0] += 1
            return m.group(1) + symbol if count[0] % 2 else symbol + m.group(2)

        text = re.sub(r"(\s*)\b%s\b(\s*)" % words, sub, text)
    return text


def shell(text):
    lead = text[:len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()):]
    text = text.strip()
    phrases = [w for w, _, _ in SHELL] + [w for w, _ in QUOTES]
    text = protect(text, phrases)
    text = join_letters(text)
    for words, fixed in FIXES.items():
        text = re.sub(r"\b" + words + r"\b", lambda m, f=fixed: f, text)
    text = text.replace("\t", "\x01")   # a real Tab would be eaten by the word splitting below
    for words in COMPOUNDS:
        text = re.sub(r"\b" + words + r"\b", words.replace(" ", "-"), text)
    for words, symbol in DASHES:
        text = re.sub(r"\b" + words + r"\b\s*", lambda m, s=symbol: s, text)
    text = pair_quotes(text)
    text = mark_leading(text)
    for words, symbol, join in SHELL:
        pattern = {"both": r"\s*\b%s\b\s*", "next": r"\b%s\b\s*", "prev": r"\s*\b%s\b",
                   "none": r"\b%s\b"}[join] % words
        text = re.sub(pattern, lambda m, s=symbol: s, text)
    text = re.sub(r"\s*\x01\s*", "\t", text)   # Tab sticks to its neighbours: "ls tab" -> "ls<Tab>"
    return lead + restore(text, phrases) + trail


# Vosk sometimes hears a click, pop or beep as a one word sentence. If the whole
# phrase is just one of these words it is thrown away. Empty the set to switch off.
DROP_ALONE = {"the"}

# Say the first phrase to start typing in CAPITALS and the second to stop, for a whole sentence
# or just a few words: "send caps on urgent caps off now" types "send URGENT now". It carries
# on from one phrase to the next until you say the second phrase or let go of the talk key. Say
# "literal caps on" to type the words themselves. Change the words in your own rules file, for
# example:  CAPS["on"] = "shout"
CAPS = {"on": "caps on", "off": "caps off"}
CAPS_ON, CAPS_OFF = "\x02", "\x03"     # stand-ins for the two phrases while the rules run


def _caps_file():
    import os
    return os.path.join(os.path.dirname(_state_file()), "caps")


def _caps_on():
    """True while capitals are switched on. The state is a small file, which the service
    removes when dictation stops, so capitals can never stay on by accident."""
    try:
        with open(_caps_file()) as f:
            return f.read().strip() == "1"
    except OSError:
        return False


def _set_caps(on):
    import os
    try:
        if on:
            _write_file(_caps_file(), "1")
        else:
            os.remove(_caps_file())
    except OSError:
        pass        # failing to write is harmless: capitals just end with this phrase


def _type_with_caps(text, typed_by):
    """Run the typing rules over text that may contain the capitals phrases."""
    on = _caps_on()
    words = [CAPS["on"], CAPS["off"]]
    pattern = r"\s*\b(%s)\b\s*" % "|".join(re.escape(w) for w in words)
    protected = text
    for i, w in enumerate(words):           # "literal caps on" is typed as words
        protected = protected.replace("literal " + w, "\x04%d\x04" % i)
    marked = re.sub(pattern, lambda m: " %s " % (CAPS_ON if m.group(1).lower() == CAPS["on"].lower() else CAPS_OFF),
                    protected, flags=re.IGNORECASE)
    if marked == text and not on:
        return typed_by(text)
    typed = typed_by(marked)
    for i, w in enumerate(words):
        typed = typed.replace("\x04%d\x04" % i, w)
    start = on
    out = []
    for ch in typed:
        if ch == CAPS_ON:
            on = True
        elif ch == CAPS_OFF:
            on = False
        elif on:
            ch = ch.upper()
        out.append(ch)
    typed = "".join(out)
    typed = re.sub(r"\s*%s\s*" % CAPS_ON, " ", typed)
    typed = re.sub(r"\s*%s\s*(?=[,.;:!?)\]}]|$)" % CAPS_OFF, "", typed)
    typed = re.sub(r"\s*%s\s*" % CAPS_OFF, " ", typed)
    if not text[:1].isspace():
        typed = typed.lstrip(" ")
    if not text[-1:].isspace():
        typed = typed.rstrip(" ")
    if on != start:
        _set_caps(on)
        log("capitals %s" % ("on" if on else "off"))
    return typed


def nerd_dictation_process(text):
    global _forced
    load_user_rules()               # picks up edits you saved since the last time
    _follow_state_file()            # and a mode picked from the panel menu
    phrase = text.strip().lower()
    if phrase in MODE_PHRASES:
        _forced = MODE_PHRASES[phrase]
        _save_forced()
        log("switched by voice: %s" % ("follows the window" if _forced is None else
                                        "command mode" if _forced == "shell" else "text mode"))
        return ""
    if phrase in DROP_ALONE:
        return ""
    return _type_with_caps(text, shell if current_mode() == "shell" else prose)


_rules_seen = {"checked": False, "stamp": None, "builtin": None}


def _rules_path():
    import os
    return os.environ.get("NN_USER_RULES") or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
        "nerd-natter", "user-rules.py")


def _remember_builtin():
    import copy
    return {n: copy.deepcopy(v) for n, v in globals().items()
            if isinstance(v, (list, dict, set)) and not n.startswith("_")}


def _restore(snapshot):
    g = globals()
    for name, original in snapshot.items():
        import copy
        current, fresh = g[name], copy.deepcopy(original)
        if isinstance(current, list):
            current[:] = fresh
        else:
            current.clear()
            current.update(fresh)


def _restore_builtin():
    _restore(_rules_seen["builtin"])


def _shared_rules_path():
    """The rules file shared through git, or None when sharing is off. The shared copy is
    kept in the "shared" folder next to your own rules file (see nn-ctl rules-sync)."""
    import os
    if os.environ.get("NN_RULES_GIT") != "1":
        return None
    folder = os.path.join(os.path.dirname(_rules_path()), "shared")
    path = os.path.normpath(os.path.join(folder, os.environ.get("NN_RULES_FILE") or "user-rules.py"))
    return path if path.startswith(folder + os.sep) else None    # never outside the shared folder


def _stamp(path):
    import os
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def load_user_rules():
    """Run the rules files, and run them again whenever you save a change to one of them.

    Two files can be used, in this order, so that yours always has the last word:
      1. the shared rules (only when sharing through git is enabled): ~/.config/nerd-natter/shared/
      2. your own local rules: ~/.config/nerd-natter/user-rules.py (create it with: nn-ctl rules)
    They run inside this file, so they can change the lists above directly, for example
        FIXES["pseudo"] = "sudo"          TERMINALS.add("my-terminal")
        SHELL.append(("hash tag", "#", "next"))
    Edits apply the next time you dictate, no restart needed. A mistake in a file
    leaves the other rules working.
    """
    shared, local = _shared_rules_path(), _rules_path()
    paths = [p for p in (shared, local) if p]
    stamps = tuple(_stamp(p) for p in paths)
    first = not _rules_seen["checked"]
    if not first and stamps == _rules_seen["stamp"]:
        return                      # nothing changed
    old = _rules_seen["stamp"] if isinstance(_rules_seen["stamp"], tuple) else ()
    if first:
        _rules_seen["builtin"] = _remember_builtin()
    else:
        _restore_builtin()          # forget the old version of your rules before reading the new ones
    _rules_seen.update(checked=True, stamp=stamps)
    for i, (path, stamp) in enumerate(zip(paths, stamps)):
        shared_one = path == shared
        if stamp is None:
            if not first and len(old) == len(paths) and old[i] is not None:
                log("the %s is gone, using the other rules" % ("shared rules file" if shared_one else "your rules file"))
            continue
        before = _remember_builtin()
        try:
            with open(path) as f:
                exec(compile(f.read(), path, "exec"), globals())
            log("%s %s from %s" % ("loaded" if first else "reloaded",
                                   "the shared rules" if shared_one else "your rules", path))
        except Exception as e:      # a typo in your file must never stop dictation
            _restore(before)
            log("could not use %s: %s (the other rules are still working)" % (path, e))


load_user_rules()


if __name__ == "__main__":
    import sys as _sys
    if len(_sys.argv) >= 2 and _sys.argv[1] == "--window":
        # Which window has the focus, as the window system itself says (used by nn-ctl detect)
        _found, _how, _why = _ask_window_system()
        print(_found if _found else "unknown (%s)" % _why)
        raise SystemExit(0)
    if len(_sys.argv) >= 2 and _sys.argv[1] == "--mode":
        # Used by the panel icon: which mode would a window of this class be typed in?
        if "--report" in _sys.argv and len(_sys.argv) > 2 and _valid_class(_sys.argv[2].lower()):
            try:     # the panel applet tells the service which window has the focus
                _write_file(_window_file(), _sys.argv[2].lower())
            except OSError:
                pass
        _mode, _who = _read_state()
        print(*mode_for(_sys.argv[2] if len(_sys.argv) > 2 else "", _mode, _who or "voice"))
        raise SystemExit(0)
    # Try the rules without speaking:  python3 nn-config.py "ls slash e t c"
    for line in _sys.argv[1:]:
        print("command mode:", repr(shell(line)))
        print("text mode:   ", repr(prose(line)))
