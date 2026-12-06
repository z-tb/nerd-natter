"""The service's control socket: what the key watcher and the applet talk to."""
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers


class ModelLoadingLine(unittest.TestCase):
    def test_says_loading_until_the_model_is_ready(self):
        ctl = helpers.load("nn_server.py").Controller()
        ctl.model_ready = False
        self.assertEqual(ctl.model_line(), "model loading")
        ctl.model_ready = True
        self.assertEqual(ctl.model_line(), "model ready")

    def test_new_watchers_are_told_the_model_state(self):
        import queue
        ctl = helpers.load("nn_server.py").Controller()
        ctl.model_ready = False
        q = queue.Queue()
        ctl.subscribe(q)
        self.assertEqual(q.get_nowait(), "state idle 0")
        self.assertEqual(q.get_nowait(), "model loading")


class FakeController:
    """Stands in for the real controller, which needs nerd-dictation and a model."""

    def __init__(self):
        self.calls = []
        self.queues = []

    def down(self): self.calls.append("down"); return "OK"
    def up(self): self.calls.append("up"); return "OK"
    def on(self): self.calls.append("on"); return "OK"
    def off(self): self.calls.append("off"); return "OK"
    def status(self): return "OK idle"

    def set_handsfree(self, value):
        self.calls.append(("handsfree", value))
        return "OK"

    def subscribe(self, q):
        self.queues.append(q)
        q.put("state idle 0")

    def unsubscribe(self, q):
        self.queues.remove(q)


class ControlSocket(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server_module = helpers.load("nn_server.py")
        cls.tmp = helpers.tempdir()
        cls.path = os.path.join(cls.tmp.name, "control.sock")
        cls.fake = FakeController()
        cls.server_module.ctl = cls.fake
        old = os.umask(0o177)
        try:
            cls.server = cls.server_module.Server(cls.path, cls.server_module.Handler)
        finally:
            os.umask(old)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def ask(self, text):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(self.path)
            s.sendall((text + "\n").encode())
            return s.makefile().readline().strip()

    def test_ping(self):
        self.assertEqual(self.ask("ping"), "OK pong")

    def test_status(self):
        self.assertEqual(self.ask("status"), "OK idle")

    def test_press_and_release(self):
        self.fake.calls.clear()
        self.assertEqual(self.ask("down"), "OK")
        self.assertEqual(self.ask("up"), "OK")
        self.assertEqual(self.fake.calls, ["down", "up"])

    def test_hands_free_switch(self):
        self.fake.calls.clear()
        self.ask("handsfree on")
        self.ask("handsfree off")
        self.ask("handsfree toggle")
        self.assertEqual(self.fake.calls, [("handsfree", True), ("handsfree", False), ("handsfree", None)])

    def test_unknown_commands_are_refused(self):
        self.assertTrue(self.ask("rm -rf").startswith("ERR"))
        self.assertTrue(self.ask("handsfree maybe").startswith("ERR"))
        self.assertTrue(self.ask("").startswith("ERR"))

    def test_watch_streams_state(self):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(self.path)
            s.sendall(b"watch\n")
            self.assertEqual(s.makefile().readline().strip(), "state idle 0")

    def test_only_you_can_open_the_socket(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode) & 0o077, 0)

    def test_there_is_no_network_port(self):
        # the server class is file-socket only
        self.assertEqual(self.server.address_family, socket.AF_UNIX)


class PatchesToNerdDictation(unittest.TestCase):
    """nerd-dictation is patched from the diff files in patches/, on a copy, at start-up."""

    def setUp(self):
        self.m = helpers.load("nn_server.py")

    def test_the_patch_files_are_there(self):
        names = sorted(n for n in os.listdir(helpers.path("patches")) if n.endswith(".patch"))
        self.assertEqual(len(names), 2, names)

    def test_an_unknown_version_is_skipped_not_broken(self):
        source = "print('some other nerd-dictation')\n"
        patched, report = self.m.apply_patches(source, helpers.path("patches"))
        self.assertEqual(patched, source)
        self.assertTrue(report and not any(ok for _, ok, _ in report))

    def test_a_missing_folder_changes_nothing(self):
        patched, report = self.m.apply_patches("x\n", "/nonexistent/patches")
        self.assertEqual(patched, "x\n")
        self.assertFalse(report[0][1])

    DIFF = "--- a/f\n+++ b/f\n@@ -3,4 +3,5 @@\n c\n-d\n+D\n+D2\n \n e\n"

    def test_a_hunk_may_sit_away_from_where_the_diff_says(self):
        src = "x\ny\nz\nw\nc\nd\n\ne\nend\n"      # the block is two lines further down
        self.assertEqual(self.m.apply_diff(src, self.DIFF), "x\ny\nz\nw\nc\nD\nD2\n\ne\nend\n")

    def test_a_blank_context_line_survives_editors_stripping_the_space(self):
        stripped = self.DIFF.replace("+D2\n \n", "+D2\n\n")
        src = "a\nb\nc\nd\n\ne\n"
        self.assertEqual(self.m.apply_diff(src, stripped), "a\nb\nc\nD\nD2\n\ne\n")

    def test_a_hunk_that_does_not_fit_raises(self):
        with self.assertRaises(ValueError):
            self.m.apply_diff("nothing like it\n", self.DIFF)

    def test_finals_only_flag_is_passed_only_when_it_is_understood(self):
        c = self.m.Controller.__new__(self.m.Controller)
        with mock.patch.object(self.m, "FINALS_FLAG", True), mock.patch.object(self.m, "LIVE", False):
            self.assertIn("--finals-only", c.begin_cmd())
        with mock.patch.object(self.m, "FINALS_FLAG", False), mock.patch.object(self.m, "LIVE", False):
            self.assertNotIn("--finals-only", c.begin_cmd())     # an unpatched nerd-dictation would refuse it
        with mock.patch.object(self.m, "FINALS_FLAG", True), mock.patch.object(self.m, "LIVE", True):
            self.assertNotIn("--finals-only", c.begin_cmd())

    @unittest.skipUnless(os.environ.get("NN_TEST_ND") and os.path.isfile(os.environ.get("NN_TEST_ND", "")),
                         "set NN_TEST_ND=/path/to/nerd-dictation (the file) to check the real one")
    def test_all_patches_apply_to_the_tested_version(self):
        with open(os.environ["NN_TEST_ND"], encoding="utf-8") as f:
            patched, report = self.m.apply_patches(f.read(), helpers.path("patches"))
        self.assertEqual([(n, why) for n, ok, why in report if not ok], [], "patches that no longer apply")
        compile(patched, "nerd-dictation", "exec")   # and the result is still valid Python
        self.assertIn('"--finals-only"', patched)

    @unittest.skipUnless(shutil.which("patch") and os.environ.get("NN_TEST_ND") and os.path.isfile(os.environ.get("NN_TEST_ND", "")),
                         "needs the patch tool and NN_TEST_ND")
    def test_the_diffs_are_ordinary_diffs(self):
        """The same files must work with GNU patch, so they can be sent to nerd-dictation."""
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(os.environ["NN_TEST_ND"], os.path.join(tmp, "nerd-dictation"))
            for name in sorted(os.listdir(helpers.path("patches"))):
                with open(helpers.path("patches/" + name)) as f:
                    r = subprocess.run(["patch", "-p1", "--fuzz=0"], cwd=tmp, stdin=f, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, name + r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()


class CapitalsEndWithDictation(unittest.TestCase):
    """Capitals are switched on by voice (a file written by the typing rules); stopping removes it."""

    def setUp(self):
        self.server = helpers.load("nn_server.py")
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.file = os.path.join(self.tmp.name, "caps")
        self.server.CAPS_FILE = self.file
        self.ctl = self.server.Controller()

    def test_stopping_removes_the_file(self):
        with open(self.file, "w") as f:
            f.write("1")
        self.ctl.active = True
        self.ctl.suspend_nd = lambda: None
        self.ctl.off()
        self.assertFalse(os.path.exists(self.file))

    def test_a_failed_stop_removes_it_too(self):
        with open(self.file, "w") as f:
            f.write("1")
        self.ctl.active = True
        self.ctl.suspend_nd = mock.Mock(side_effect=RuntimeError("stuck"))
        self.ctl.off()
        self.assertFalse(os.path.exists(self.file))

    def test_clearing_twice_is_fine(self):
        self.ctl.clear_caps()
        self.ctl.clear_caps()
