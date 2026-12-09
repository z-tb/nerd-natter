import io
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers


def fresh():
    """A fresh copy of nn-config.py with no leftover state from other tests."""
    return helpers.load("nn-config.py")


class ShellRules(unittest.TestCase):
    """What gets typed in a terminal."""

    @classmethod
    def setUpClass(cls):
        cls.m = fresh()

    def check(self, spoken, typed):
        self.assertEqual(self.m.shell(spoken), typed, spoken)

    def test_tab_key(self):
        self.check("ls tab", "ls\t")
        self.check("tab", "\t")

    def test_paths(self):
        self.check("ls slash e t c", "ls /etc")
        self.check("c d slash e t c", "cd /etc")
        self.check("cat slash e t c slash past w d", "cat /etc/passwd")
        self.check("cat file dot txt", "cat file.txt")

    def test_flags(self):
        self.check("hail minus 100 slash var slash logs lashed his log", "tail -100 /var/log/syslog")
        self.check("grep double dash help", "grep --help")

    def test_misheard_words(self):
        self.check("system control daemon reload", "systemctl daemon-reload")
        self.check("cat flash at sea slash hosts hope to grab fu", "cat /etc/hosts | grep foo")

    def test_symbols(self):
        self.check("make double ampersand ls", "make && ls")
        self.check("ls pipe wc", "ls | wc")
        self.check("make semi colon ls", "make; ls")
        self.check("make semi-colon ls", "make; ls")
        self.check("echo quote hello world quote", 'echo "hello world"')

    def test_literal_keeps_the_word(self):
        self.assertIn("slash", self.m.shell("echo literal slash"))


class TextRules(unittest.TestCase):
    """What gets typed everywhere else."""

    @classmethod
    def setUpClass(cls):
        cls.m = fresh()

    def test_punctuation(self):
        self.assertEqual(self.m.prose("hello comma world"), "hello, world")
        self.assertEqual(self.m.prose("really question mark"), "really?")
        self.assertEqual(self.m.prose("stop period"), "stop.")

    def test_literal(self):
        self.assertEqual(self.m.prose("say literal comma"), "say comma")

    def test_symbol_words_stay_words(self):
        self.assertIn("slash", self.m.prose("slash"))


class WindowDetection(unittest.TestCase):
    """Is the window a terminal? Uses a stand-in xdotool, so no display is needed."""

    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.state)
        env = {"PATH": self.tmp.name + os.pathsep + os.environ["PATH"], "NN_STATE_DIR": self.state}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        quiet = mock.patch("sys.stderr", io.StringIO())   # the rules log which mode they chose
        quiet.start()
        self.addCleanup(quiet.stop)
        self.m = fresh()

    def window(self, name):
        helpers.fake_command(self.tmp.name, "xdotool", output=name)
        self.m._class_cache.update(at=0.0, value="")

    def test_class_is_lowercased(self):
        self.window("Gnome-terminal")
        self.assertEqual(self.m.active_class(), "gnome-terminal")

    def test_terminal_windows_get_command_mode(self):
        for name in ("Gnome-terminal", "gnome-terminal-server", "XTerm", "kitty", "Alacritty"):
            self.window(name)
            self.assertEqual(self.m.nerd_dictation_process("double ampersand"), "&&", name)

    def test_other_windows_get_text_mode(self):
        for name in ("Firefox", "code", "Thunderbird"):
            self.window(name)
            self.assertNotEqual(self.m.nerd_dictation_process("double ampersand"), "&&", name)

    def test_unreadable_window_falls_back_to_text(self):
        helpers.fake_command(self.tmp.name, "xdotool", stderr="Can not open display", exit_code=1)
        self.m._class_cache.update(at=0.0, value="")
        with mock.patch("sys.stderr"):
            self.assertEqual(self.m.active_class(), "")
        self.assertNotEqual(self.m.nerd_dictation_process("double ampersand"), "&&")

    def test_missing_xdotool_does_not_crash(self):
        os.environ["PATH"] = self.tmp.name   # nothing installed here
        self.m._class_cache.update(at=0.0, value="")
        with mock.patch("sys.stderr"):
            self.assertEqual(self.m.active_class(), "")

    def test_common_terminals_are_listed(self):
        for name in ("gnome-terminal-server", "gnome-terminal", "xterm", "kitty", "alacritty",
                     "konsole", "tilix", "mate-terminal"):
            self.assertIn(name, self.m.TERMINALS)


class VoiceSwitch(unittest.TestCase):
    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"NN_STATE_DIR": self.tmp.name,
                                               "PATH": self.tmp.name + os.pathsep + os.environ["PATH"]})
        patcher.start()
        self.addCleanup(patcher.stop)
        helpers.fake_command(self.tmp.name, "xdotool", output="Firefox")
        self.m = fresh()

    def test_command_mode_then_back(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(self.m.nerd_dictation_process("command mode"), "")
            self.assertEqual(self.m.nerd_dictation_process("double ampersand"), "&&")
            self.assertEqual(self.m.mode_for("firefox", self.m._read_forced()), ("command", "voice"))
            self.assertEqual(self.m.nerd_dictation_process("automatic mode"), "")
        self.assertEqual(self.m.mode_for("firefox", self.m._read_forced()), ("text", "auto"))

    def test_the_alone_is_dropped(self):
        self.assertEqual(self.m.nerd_dictation_process("the"), "")


class TabInText(unittest.TestCase):
    def test_tab_key_phrase_only(self):
        m = fresh()
        self.assertEqual(m.prose("hello tab key world"), "hello\t world")
        self.assertEqual(m.prose("open a new tab"), "open a new tab")


class SharedAndLocalRules(unittest.TestCase):
    """The shared rules (from git) load first and your own local rules have the last word."""

    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.local = os.path.join(self.tmp.name, "user-rules.py")
        os.makedirs(os.path.join(self.tmp.name, "shared"))
        self.shared = os.path.join(self.tmp.name, "shared", "user-rules.py")

    def load(self, git="1", **more):
        env = {"NN_USER_RULES": self.local, "NN_RULES_GIT": git, "NN_STATE_DIR": self.tmp.name,
               "NN_DEFAULT_MODE": "command"}
        env.update(more)
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fresh()

    def put(self, path, text):
        with open(path, "w") as f:
            f.write(text)
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000 * self.bump()))

    _n = 0

    def bump(self):
        SharedAndLocalRules._n += 1
        return SharedAndLocalRules._n

    def test_shared_rules_apply(self):
        self.put(self.shared, 'FIXES["zorp"] = "zap"\n')
        m = self.load()
        self.assertEqual(m.nerd_dictation_process("zorp ls"), "zap ls")

    def test_local_rules_win(self):
        self.put(self.shared, 'FIXES["zorp"] = "from shared"\n')
        self.put(self.local, 'FIXES["zorp"] = "from local"\n')
        m = self.load()
        self.assertEqual(m.nerd_dictation_process("zorp"), "from local")

    def test_both_add_their_own_rules(self):
        self.put(self.shared, 'FIXES["one"] = "1st"\n')
        self.put(self.local, 'FIXES["two"] = "2nd"\n')
        m = self.load()
        self.assertEqual(m.nerd_dictation_process("one two"), "1st 2nd")

    def test_shared_rules_are_ignored_unless_enabled(self):
        self.put(self.shared, 'FIXES["zorp"] = "zap"\n')
        m = self.load(git="0")
        self.assertEqual(m.nerd_dictation_process("zorp ls"), "zorp ls")

    def test_changes_to_either_file_apply_without_a_restart(self):
        self.put(self.shared, 'FIXES["one"] = "1st"\n')
        self.put(self.local, 'FIXES["two"] = "2nd"\n')
        m = self.load()
        self.assertEqual(m.nerd_dictation_process("one two"), "1st 2nd")
        self.put(self.shared, 'FIXES["one"] = "first"\n')
        self.assertEqual(m.nerd_dictation_process("one two"), "first 2nd")
        self.put(self.local, 'FIXES["two"] = "second"\n')
        self.assertEqual(m.nerd_dictation_process("one two"), "first second")
        os.remove(self.shared)
        self.assertEqual(m.nerd_dictation_process("one two"), "one second")

    def test_a_mistake_in_one_file_leaves_the_other_working(self):
        self.put(self.shared, 'FIXES["one"] = "1st"\n')
        self.put(self.local, 'FIXES[\n')
        m = self.load()
        self.assertEqual(m.nerd_dictation_process("one two"), "1st two")
        self.put(self.local, 'FIXES["two"] = "2nd"\n')
        self.put(self.shared, 'oops(\n')
        self.assertEqual(m.nerd_dictation_process("one two"), "one 2nd")

    def test_the_shared_file_cannot_be_outside_the_shared_folder(self):
        m = self.load(NN_RULES_FILE="../user-rules.py")
        self.assertIsNone(m._shared_rules_path())
        m = self.load(NN_RULES_FILE="/etc/passwd")
        self.assertIsNone(m._shared_rules_path())

    def test_another_file_name_in_the_repository(self):
        self.put(os.path.join(self.tmp.name, "shared", "voice.py"), 'FIXES["one"] = "1st"\n')
        m = self.load(NN_RULES_FILE="voice.py")
        self.assertEqual(m.nerd_dictation_process("one"), "1st")


class SpokenCapitals(unittest.TestCase):
    """Say "caps on" and "caps off" to type some words, or a whole sentence, in capitals."""

    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"NN_STATE_DIR": self.tmp.name, "NN_DEFAULT_MODE": "text"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.m = fresh()

    def say(self, text):
        return self.m.nerd_dictation_process(text)

    def test_part_of_a_sentence(self):
        self.assertEqual(self.say("send caps on urgent caps off now"), "send URGENT now")

    def test_next_to_punctuation(self):
        self.assertEqual(self.say("send caps on urgent caps off comma now"), "send URGENT, now")

    def test_carries_on_between_phrases_until_caps_off(self):
        self.assertEqual(self.say("caps on"), "")
        self.assertEqual(self.say("hello world"), "HELLO WORLD")
        self.assertEqual(self.say("and more"), "AND MORE")
        self.assertEqual(self.say("caps off"), "")
        self.assertEqual(self.say("hello world"), "hello world")

    def test_a_phrase_can_start_in_capitals_and_stop_midway(self):
        self.say("caps on")
        self.assertEqual(self.say("hello caps off world"), "HELLO world")
        self.assertEqual(self.say("again"), "again")

    def test_the_service_removing_the_file_ends_capitals(self):
        self.say("caps on")
        os.remove(os.path.join(self.tmp.name, "caps"))      # what the service does when dictation stops
        self.assertEqual(self.say("hello"), "hello")

    def test_literal_types_the_words(self):
        self.assertEqual(self.say("literal caps on please"), "caps on please")

    def test_normal_text_is_untouched(self):
        self.assertEqual(self.say("hello comma world"), "hello, world")

    def test_command_mode(self):
        with mock.patch.dict(os.environ, {"NN_DEFAULT_MODE": "command"}):
            m = fresh()
            self.assertEqual(m.nerd_dictation_process("echo caps on hello caps off double ampersand ls"),
                             "echo HELLO && ls")

    def test_change_the_words_in_your_rules(self):
        rules = os.path.join(self.tmp.name, "user-rules.py")
        with open(rules, "w") as f:
            f.write('CAPS["on"] = "shout"\nCAPS["off"] = "calm"\n')
        with mock.patch.dict(os.environ, {"NN_USER_RULES": rules}):
            m = fresh()
            self.assertEqual(m.nerd_dictation_process("say shout hello calm now"), "say HELLO now")


class WindowFromPanelApplet(unittest.TestCase):
    """When xdotool cannot see the focused window (inside the container), use what the applet wrote."""

    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.state)
        env = {"PATH": self.tmp.name, "NN_STATE_DIR": self.state}   # no xdotool on this PATH
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        quiet = mock.patch("sys.stderr", io.StringIO())
        quiet.start()
        self.addCleanup(quiet.stop)
        self.m = fresh()

    def test_the_applet_wins_over_a_confused_xdotool(self):
        helpers.fake_command(self.tmp.name, "xdotool", output="Navigator")
        with open(os.path.join(self.state, "window"), "w") as f:
            f.write("xterm")
        self.m._class_cache.update(at=0.0, value="")
        self.assertEqual(self.m.active_class(), "xterm")

    def test_an_old_xdotool_is_helped_by_xprop(self):
        folder = self.tmp.name
        with open(os.path.join(folder, "xdotool"), "w") as f:
            f.write("#!/bin/sh\n[ \"$2\" = getwindowclassname ] && { echo 'xdotool: Unknown command: getwindowclassname' >&2; exit 1; }\necho 4242\n")
        helpers.fake_command(folder, "xprop", output='WM_CLASS(STRING) = "xterm", "XTerm"')
        os.chmod(os.path.join(folder, "xdotool"), 0o755)
        self.m._class_cache.update(at=0.0, value="")
        self.assertEqual(self.m.active_class(), "xterm")

    def test_odd_characters_in_a_class_are_dropped(self):
        helpers.fake_command(self.tmp.name, "xdotool", output="\x1b\u200b\n")
        self.m._class_cache.update(at=0.0, value="")
        self.assertEqual(self.m.active_class(), "")

    def test_uses_the_file_when_xdotool_cannot_say(self):
        with open(os.path.join(self.state, "window"), "w") as f:
            f.write("XTerm\n")
        self.m._class_cache.update(at=0.0, value="")
        self.assertEqual(self.m.active_class(), "xterm")
        self.m._class_cache.update(at=0.0, value="")
        self.assertEqual(self.m.nerd_dictation_process("double quote hi double quote"), '"hi"')

    def test_no_file_and_no_xdotool_means_text(self):
        self.m._class_cache.update(at=0.0, value="")
        self.assertEqual(self.m.active_class(), "")
        self.assertEqual(self.m.nerd_dictation_process("question mark"), "?")

    def run_mode(self, *args):
        return subprocess.run([sys.executable, helpers.path("nn-config.py"), "--mode", *args],
                              capture_output=True, text=True, env=dict(os.environ, NN_STATE_DIR=self.state))

    def test_the_applet_tells_the_service_which_window_has_focus(self):
        r = self.run_mode("XTerm", "--report")
        self.assertEqual(r.stdout.strip(), "command auto", r.stderr)
        with open(os.path.join(self.state, "window")) as f:
            self.assertEqual(f.read(), "xterm")

    def test_just_asking_does_not_change_what_the_service_believes(self):
        self.run_mode("x")                      # nn-ctl check and detect ask like this
        self.assertFalse(os.path.exists(os.path.join(self.state, "window")))

    def test_an_error_message_is_never_taken_for_a_window(self):
        self.run_mode("xdotool: unknown command: getwindowclassname", "--report")
        self.assertFalse(os.path.exists(os.path.join(self.state, "window")))
        with open(os.path.join(self.state, "window"), "w") as f:     # even if one got into the file
            f.write("xdotool: unknown command: getwindowclassname")
        self.m._class_cache.update(at=0.0, value="")
        self.assertEqual(self.m.active_class(), "")

    def test_window_option_prints_the_class(self):
        helpers.fake_command(self.tmp.name, "xdotool", output="XTerm")
        r = subprocess.run([sys.executable, helpers.path("nn-config.py"), "--window"], capture_output=True, text=True,
                           env=dict(os.environ, PATH=self.tmp.name))
        self.assertEqual(r.stdout.strip(), "xterm")

    def test_files_are_replaced_in_one_step(self):
        path = os.path.join(self.state, "mode")
        self.m._write_file(path, "shell voice")
        self.m._write_file(path, "")
        self.assertEqual(os.listdir(self.state), ["mode"])      # no leftover temporary file
        self.assertEqual(open(path).read(), "")


class ModeFromPanelMenu(unittest.TestCase):
    """The panel menu picks a mode by writing the state file; the running service follows it."""

    def test_follows_the_file(self):
        with helpers.tempdir() as tmp, mock.patch.dict(os.environ, {"NN_STATE_DIR": tmp}):
            m = fresh()
            state = os.path.join(tmp, "mode")
            for written, typed in [("shell default", "&&"), ("prose default", "double ampersand"),
                                   ("shell default", "&&"), ("", "double ampersand")]:
                with open(state, "w") as f:
                    f.write(written)
                with mock.patch.object(m, "active_class", return_value="firefox"):
                    self.assertEqual(m.nerd_dictation_process("double ampersand"), typed, written)

    def test_missing_file_keeps_what_we_have(self):
        with helpers.tempdir() as tmp, mock.patch.dict(os.environ, {"NN_STATE_DIR": tmp, "NN_DEFAULT_MODE": "command"}):
            m = fresh()
            with mock.patch.object(m, "active_class", return_value="firefox"):
                self.assertEqual(m.nerd_dictation_process("double ampersand"), "&&")


class YourOwnRules(unittest.TestCase):
    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.rules = os.path.join(self.tmp.name, "user-rules.py")
        patcher = mock.patch.dict(os.environ, {"NN_USER_RULES": self.rules})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_your_rules_are_applied(self):
        with open(self.rules, "w") as f:
            f.write('FIXES["bar"] = "baz"\nTERMINALS.add("my-term")\n')
        with mock.patch("sys.stderr"):
            m = fresh()
        self.assertIn("my-term", m.TERMINALS)
        self.assertEqual(m.shell("bar"), "baz")

    def test_a_mistake_in_your_rules_does_not_break_typing(self):
        with open(self.rules, "w") as f:
            f.write("this is not python (\n")
        with mock.patch("sys.stderr"):
            m = fresh()
        self.assertEqual(m.shell("ls slash e t c"), "ls /etc")

    def test_no_rules_file_is_fine(self):
        m = fresh()
        self.assertEqual(m.shell("ls slash e t c"), "ls /etc")

    def write(self, text, newer=0):
        with open(self.rules, "w") as f:
            f.write(text)
        t = os.stat(self.rules).st_mtime + newer
        os.utime(self.rules, (t, t))   # editors save at different moments; make sure the change is seen

    def test_edits_apply_without_a_restart(self):
        self.write('FIXES["bar"] = "baz"\n')
        with mock.patch("sys.stderr"):
            m = fresh()
            self.assertEqual(m.shell("bar"), "baz")
            self.write('FIXES["bar"] = "qux"\n', newer=5)
            m.load_user_rules()
            self.assertEqual(m.shell("bar"), "qux")

    def test_removed_entries_stop_applying(self):
        self.write('FIXES["bar"] = "baz"\n')
        with mock.patch("sys.stderr"):
            m = fresh()
            self.write("# nothing now\n", newer=5)
            m.load_user_rules()
        self.assertEqual(m.shell("bar"), "bar")
        self.assertEqual(m.shell("pseudo"), "sudo")   # built-in fixes are still there

    def test_a_broken_edit_falls_back_and_a_fixed_one_recovers(self):
        self.write('FIXES["bar"] = "baz"\n')
        with mock.patch("sys.stderr"):
            m = fresh()
            self.write("FIXES {\n", newer=5)
            m.load_user_rules()
            self.assertEqual(m.shell("bar pseudo"), "bar sudo")
            self.write('FIXES["bar"] = "baz"\n', newer=10)
            m.load_user_rules()
            self.assertEqual(m.shell("bar"), "baz")

    def test_deleting_the_file_returns_to_the_built_in_rules(self):
        self.write('FIXES["bar"] = "baz"\n')
        with mock.patch("sys.stderr"):
            m = fresh()
            os.remove(self.rules)
            m.load_user_rules()
        self.assertEqual(m.shell("bar"), "bar")


class DefaultMode(unittest.TestCase):
    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        env = {"NN_STATE_DIR": self.tmp.name, "NN_USER_RULES": os.path.join(self.tmp.name, "none.py"),
               "PATH": self.tmp.name + os.pathsep + os.environ["PATH"]}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        helpers.fake_command(self.tmp.name, "xdotool", output="Firefox")

    def load(self, value):
        with mock.patch.dict(os.environ, {"NN_DEFAULT_MODE": value}), mock.patch("sys.stderr"):
            return fresh()

    def test_automatic_follows_the_window(self):
        m = self.load("auto")
        self.assertEqual(m.nerd_dictation_process("double ampersand"), "double ampersand")

    def test_command_default_types_symbols_in_any_window(self):
        m = self.load("command")
        self.assertEqual(m.nerd_dictation_process("double ampersand"), "&&")

    def test_text_default_keeps_normal_text_even_in_a_terminal(self):
        helpers.fake_command(self.tmp.name, "xdotool", output="Gnome-terminal")
        m = self.load("text")
        self.assertEqual(m.nerd_dictation_process("double ampersand"), "double ampersand")

    def test_automatic_mode_by_voice_overrides_the_default(self):
        m = self.load("command")
        with mock.patch("sys.stderr"):
            m.nerd_dictation_process("automatic mode")
        self.assertEqual(m.nerd_dictation_process("double ampersand"), "double ampersand")

    def test_the_panel_can_tell_a_default_from_a_voice_choice(self):
        self.assertEqual(self.load("auto").mode_for("firefox", None), ("text", "auto"))
        with open(os.path.join(self.tmp.name, "mode"), "w") as f:
            f.write("shell default")
        m = self.load("command")
        mode, who = m._read_state()
        self.assertEqual(m.mode_for("firefox", mode, who), ("command", "default"))


if __name__ == "__main__":
    unittest.main()
