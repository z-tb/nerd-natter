"""The parts of the Edit rules window that need no screen (the window itself is checked by hand)."""
import json
import os
import stat
import tempfile
import unittest

import helpers

ED = None


def editor():
    global ED
    if ED is None:
        ED = helpers.load("applet/nerd-natter@z-tb/rules-editor.py", "rules_editor")
    return ED


def fake_ctl(folder, body):
    """A stand-in for nn-ctl that runs the given shell commands."""
    path = os.path.join(folder, "nn-ctl")
    with open(path, "w") as f:
        f.write("#!/bin/bash\n" + body + "\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path


class StatusLine(unittest.TestCase):
    def test_each_kind_has_its_own_symbol_and_colour(self):
        ed = editor()
        ok, warn, err = (ed.status_markup(k, "x") for k in ("ok", "warn", "error"))
        self.assertIn("✅", ok)
        self.assertIn("⚠", warn)
        self.assertIn("❌", err)
        self.assertEqual(len({ok, warn, err}), 3)
        self.assertEqual(len({ed.STYLE[k][1] for k in ("ok", "warn", "error")}), 3)
        self.assertIn(ed.STYLE["ok"][1], ok)

    def test_messages_cannot_break_the_markup(self):
        text = editor().status_markup("error", "<b>& oops</b>")
        self.assertNotIn("<b>", text)
        self.assertIn("&lt;b&gt;&amp; oops", text)

    def test_an_unknown_kind_is_shown_as_an_error(self):
        self.assertIn("❌", editor().status_markup("surprise", "x"))


class ReadingResults(unittest.TestCase):
    def test_takes_the_last_json_line(self):
        out = 'some chatter\n{"level": "ok", "message": "first"}\n{"level": "warn", "message": "last", "line": 3}\n'
        r = editor().parse_result(out)
        self.assertEqual((r["level"], r["message"], r["line"]), ("warn", "last", 3))
        self.assertEqual(r["details"], "")

    def test_anything_else_is_an_error_that_shows_what_was_said(self):
        r = editor().parse_result("", "Traceback (most recent call last): boom", 1)
        self.assertEqual(r["level"], "error")
        self.assertIn("boom", r["details"])

    def test_a_made_up_level_is_not_trusted(self):
        self.assertEqual(editor().parse_result('{"level": "great", "message": "x"}')["level"], "error")


class RunningNnCtl(unittest.TestCase):
    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)

    def test_passes_the_arguments_and_reads_the_answer(self):
        ctl = fake_ctl(self.tmp.name, 'echo "{\\"level\\": \\"ok\\", \\"message\\": \\"args: $*\\"}"')
        r = editor().run_ctl(ctl, "rules-sync", "pull", "--json")
        self.assertEqual(r["level"], "ok")
        self.assertEqual(r["message"], "args: rules-sync pull --json")

    def test_a_crash_is_reported_not_raised(self):
        ctl = fake_ctl(self.tmp.name, "echo 'it broke' >&2; exit 3")
        r = editor().run_ctl(ctl, "x")
        self.assertEqual(r["level"], "error")
        self.assertIn("it broke", r["details"])

    def test_a_slow_command_is_stopped(self):
        ctl = fake_ctl(self.tmp.name, "sleep 5")
        r = editor().run_ctl(ctl, "x", timeout=1)
        self.assertEqual(r["level"], "error")
        self.assertIn("longer than", r["message"])

    def test_settings_are_read_from_config(self):
        ctl = fake_ctl(self.tmp.name, 'echo "# config file: /x"; echo NN_RULES_GIT=1; echo NN_RULES_FILE=a=b.py')
        s = editor().read_settings(ctl)
        self.assertEqual(s["NN_RULES_GIT"], "1")
        self.assertEqual(s["NN_RULES_FILE"], "a=b.py")
        self.assertNotIn("# config file: /x", s)


class SavingAndChecking(unittest.TestCase):
    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.ctl = helpers.path("nn-ctl")

    def test_a_good_file_passes_and_a_bad_one_names_the_line(self):
        ed = editor()
        self.assertEqual(ed.check_syntax(self.ctl, 'FIXES["a"] = "b"\n')["level"], "ok")
        bad = ed.check_syntax(self.ctl, 'x = 1\nFIXES[\n')
        self.assertEqual(bad["level"], "error")
        self.assertEqual(bad["line"], 2)

    def test_the_scratch_file_is_removed(self):
        before = set(os.listdir(tempfile.gettempdir()))
        editor().check_syntax(self.ctl, "x = 1\n")
        self.assertEqual(set(os.listdir(tempfile.gettempdir())) - before, set())

    def test_saving_replaces_the_file_in_one_step(self):
        ed = editor()
        path = os.path.join(self.tmp.name, "a", "b", "rules.py")
        ed.write_file(path, "one\n")
        ed.write_file(path, "two\n")
        self.assertEqual(ed.read_file(path), "two\n")
        self.assertEqual(os.listdir(os.path.dirname(path)), ["rules.py"])

    def test_a_missing_file_reads_as_empty(self):
        self.assertEqual(editor().read_file(os.path.join(self.tmp.name, "nope")), "")


if __name__ == "__main__":
    unittest.main()


class DarkColours(unittest.TestCase):
    def test_dark_and_light_backgrounds_are_told_apart(self):
        ed = editor()
        self.assertTrue(ed.is_dark(0.1, 0.1, 0.12))
        self.assertTrue(ed.is_dark(0.0, 0.17, 0.21))          # a dark blue-grey
        self.assertFalse(ed.is_dark(1, 1, 1))
        self.assertFalse(ed.is_dark(0.93, 0.93, 0.93))

    def test_the_choice_is_remembered_next_to_the_local_rules(self):
        ed = editor()
        with helpers.tempdir() as tmp:
            rules = os.path.join(tmp, "user-rules.py")
            path = ed.prefs_path(rules)
            self.assertEqual(path, os.path.join(tmp, "rules-editor.json"))
            self.assertEqual(ed.load_prefs(path), {})            # nothing chosen yet: follow the theme
            ed.save_prefs(path, {"dark_colours": True})
            self.assertEqual(ed.load_prefs(path), {"dark_colours": True})
            ed.save_prefs(path, {"dark_colours": False})
            self.assertEqual(ed.load_prefs(path), {"dark_colours": False})

    def test_a_damaged_or_missing_settings_file_is_ignored(self):
        ed = editor()
        with helpers.tempdir() as tmp:
            path = os.path.join(tmp, "rules-editor.json")
            for text in ("{not json", "[1, 2]", ""):
                with open(path, "w") as f:
                    f.write(text)
                self.assertEqual(ed.load_prefs(path), {})
        self.assertEqual(ed.prefs_path(""), "")
        ed.save_prefs("", {"dark_colours": True})                # no place to save: no error

    def test_the_dark_scheme_ships_with_readable_comments(self):
        import re
        with open(helpers.path("applet/nerd-natter@z-tb/styles/nerd-natter-dark.xml")) as f:
            xml = f.read()
        bg = re.search(r'name="text"[^>]*background="#(\w{6})"', xml).group(1)
        fg = re.search(r'name="def:comment"[^>]*foreground="#(\w{6})"', xml).group(1)

        def lum(h):
            c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        hi, lo = sorted((lum(bg), lum(fg)), reverse=True)
        self.assertGreater((hi + 0.05) / (lo + 0.05), 4.5)       # the usual readable-text limit
