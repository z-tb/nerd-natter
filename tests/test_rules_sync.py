"""Sharing the rules through git (rules_sync.py), tested against local repositories on disk."""
import os
import shutil
import subprocess
import unittest
from unittest import mock

import helpers

HAVE_GIT = shutil.which("git") is not None


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@unittest.skipUnless(HAVE_GIT, "git is not installed")
class RulesSync(unittest.TestCase):
    """Two pretend computers (A and B) share one repository."""

    def setUp(self):
        self.rs = helpers.load("rules_sync.py")
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.remote = os.path.join(self.root, "remote.git")
        git("init", "-q", "--bare", self.remote)
        git("symbolic-ref", "HEAD", "refs/heads/main", cwd=self.remote)
        # no identity, no global settings: the tool must cope on a computer that has none
        home = os.path.join(self.root, "home")
        os.makedirs(home)
        env = mock.patch.dict(os.environ, {"HOME": home, "GIT_CONFIG_GLOBAL": os.devnull,
                                           "GIT_CONFIG_SYSTEM": os.devnull, "USER": "tester"})
        env.start()
        self.addCleanup(env.stop)

    def machine(self, name, **over):
        folder = os.path.join(self.root, name)
        cfg = {"repo": "file://" + self.remote, "branch": "", "file": "user-rules.py", "key": "",
               "folder": folder, "shared": os.path.join(folder, "shared"),
               "ctl": helpers.path("nn-ctl")}
        cfg.update(over)
        return cfg

    def run_cmd(self, fn, cfg, *args):
        try:
            return fn(cfg, *args)
        except self.rs.Result as r:
            return r

    def rules(self, cfg):
        return os.path.join(cfg["shared"], cfg["file"])

    def write(self, cfg, text, mode="a"):
        with open(self.rules(cfg), mode) as f:
            f.write(text)

    def read(self, cfg):
        with open(self.rules(cfg)) as f:
            return f.read()

    def first_push(self, cfg):
        r = self.run_cmd(self.rs.cmd_push, cfg)
        self.assertEqual((r.level, r.message[:6]), ("ok", "Pushed"), r.message)
        return r

    # --- the happy path ---------------------------------------------------------------

    def test_status_before_anything_is_copied(self):
        r = self.run_cmd(self.rs.cmd_status, self.machine("A"))
        self.assertEqual(r.level, "warn")
        self.assertIn("Not copied yet", r.message)

    def test_first_push_creates_the_file_from_the_starter_template(self):
        a = self.machine("A")
        r = self.first_push(a)
        self.assertIn("created the file", r.message)
        self.assertIn("Your own typing rules", self.read(a))
        b = self.machine("B")
        self.assertEqual(self.run_cmd(self.rs.cmd_pull, b).level, "ok")
        self.assertEqual(self.read(a), self.read(b))

    def test_edit_on_one_computer_arrives_on_the_other(self):
        a, b = self.machine("A"), self.machine("B")
        self.first_push(a)
        self.run_cmd(self.rs.cmd_pull, b)
        self.write(a, 'FIXES["pseudo"] = "sudo"\n')
        self.assertEqual(self.run_cmd(self.rs.cmd_status, a).level, "warn")
        self.first_push(a)
        self.assertEqual(self.run_cmd(self.rs.cmd_status, a).level, "ok")
        r = self.run_cmd(self.rs.cmd_pull, b)
        self.assertEqual(r.level, "ok")
        self.assertIn("Pulled 1 new change", r.message)
        self.assertIn('FIXES["pseudo"]', self.read(b))

    def test_nothing_to_do_says_so(self):
        a = self.machine("A")
        self.first_push(a)
        r = self.run_cmd(self.rs.cmd_push, a)
        self.assertEqual(r.level, "ok")
        self.assertIn("Nothing to push", r.message)
        self.assertIn("Already up to date", self.run_cmd(self.rs.cmd_pull, a).message)

    def test_both_edit_different_places_and_the_push_merges(self):
        a, b = self.machine("A"), self.machine("B")
        self.first_push(a)
        self.run_cmd(self.rs.cmd_pull, b)
        self.write(a, "# added at the end by A\n")
        self.first_push(a)
        self.write(b, "# added at the top by B\n" + self.read(b), "w")
        r = self.run_cmd(self.rs.cmd_push, b)               # merges A's change first, then pushes
        self.assertEqual(r.level, "ok", r.message)
        self.run_cmd(self.rs.cmd_pull, a)
        for text in (self.read(a), self.read(b)):
            self.assertIn("# added at the end by A", text)
            self.assertIn("# added at the top by B", text)

    # --- things that go wrong ---------------------------------------------------------

    def test_pull_never_overwrites_unpushed_changes(self):
        a, b = self.machine("A"), self.machine("B")
        self.first_push(a)
        self.run_cmd(self.rs.cmd_pull, b)
        self.write(b, "# my private edit\n")
        r = self.run_cmd(self.rs.cmd_pull, b)
        self.assertEqual(r.level, "warn")
        self.assertIn("not pushed", r.message)
        self.assertIn("# my private edit", self.read(b))

    def test_a_clash_keeps_your_version_and_discard_takes_the_server_one(self):
        a, b = self.machine("A"), self.machine("B")
        self.first_push(a)
        self.run_cmd(self.rs.cmd_pull, b)
        for cfg, word in ((a, "A"), (b, "B")):
            self.write(cfg, "")
            text = self.read(cfg).replace("# FIXES[\"pseudo\"] = \"sudo\"", 'FIXES["x"] = "%s"' % word, 1)
            self.write(cfg, text, "w")
        self.first_push(a)
        r = self.run_cmd(self.rs.cmd_push, b)
        self.assertEqual(r.level, "error")
        self.assertTrue(r.extra.get("conflict"))
        self.assertIn('FIXES["x"] = "B"', self.read(b))                       # your version is kept
        backup = os.path.join(b["folder"], "shared-rules-yours.py")
        self.assertTrue(os.path.isfile(backup))
        self.assertIn("shared-rules-yours.py", r.message)
        self.assertEqual(self.run_cmd(self.rs.cmd_reset, b, False).level, "error")   # asks for --yes
        self.assertEqual(self.run_cmd(self.rs.cmd_reset, b, True).level, "ok")
        self.assertIn('FIXES["x"] = "A"', self.read(b))
        self.assertEqual(self.run_cmd(self.rs.cmd_status, b).level, "ok")

    def test_a_file_with_a_mistake_is_not_pushed(self):
        a = self.machine("A")
        self.first_push(a)
        self.write(a, "FIXES[\n")
        r = self.run_cmd(self.rs.cmd_push, a)
        self.assertEqual(r.level, "error")
        self.assertIn("line", r.message)
        with self.assertRaises(self.rs.Result) as ctx:
            self.rs.check_file(self.rules(a))
        self.assertGreater(ctx.exception.extra["line"], 0)

    def test_a_good_file_passes_the_check(self):
        a = self.machine("A")
        self.first_push(a)
        self.assertEqual(self.rs.check_file(self.rules(a)).level, "ok")

    # --- branches ---------------------------------------------------------------------

    def test_a_new_branch_is_created_by_the_first_push(self):
        a = self.machine("A")
        self.first_push(a)
        w = self.machine("W", branch="work")
        self.run_cmd(self.rs.cmd_pull, w)               # branch not on the server yet
        self.write(w, '# work phrases\n')
        r = self.first_push(w)
        self.assertIn("branch work", r.message)
        heads = subprocess.run(["git", "branch"], cwd=self.remote, capture_output=True, text=True).stdout
        self.assertIn("work", heads)
        self.assertIn("main", heads)
        w2 = self.machine("W2", branch="work")
        self.run_cmd(self.rs.cmd_pull, w2)
        self.assertIn("# work phrases", self.read(w2))
        d = self.machine("D")                           # the default branch is untouched
        self.run_cmd(self.rs.cmd_pull, d)
        self.assertNotIn("# work phrases", self.read(d))

    def test_changing_the_branch_setting_switches_the_copy(self):
        a = self.machine("A")
        self.first_push(a)
        w = self.machine("W", branch="work")
        self.run_cmd(self.rs.cmd_pull, w)
        self.write(w, "# only on work\n")
        self.first_push(w)
        plain = dict(w, branch="")
        self.assertEqual(self.run_cmd(self.rs.cmd_pull, plain).level, "ok")   # back to the default
        self.assertNotIn("# only on work", self.read(plain))
        self.assertEqual(self.run_cmd(self.rs.cmd_status, plain).extra["branch"], "main")

    def test_the_branch_is_not_switched_while_changes_are_unpushed(self):
        a = self.machine("A")
        self.first_push(a)
        self.write(a, "# unpushed\n")
        r = self.run_cmd(self.rs.cmd_pull, dict(a, branch="other"))
        self.assertEqual(r.level, "error")
        self.assertIn("not pushed", r.message)
        self.assertIn("# unpushed", self.read(a))

    # --- connection and bad input -----------------------------------------------------

    def test_test_reports_what_works(self):
        a = self.machine("A")
        r = self.run_cmd(self.rs.cmd_test, a)
        self.assertEqual(r.level, "ok")
        self.assertIn("empty", r.message)
        self.first_push(a)
        r = self.run_cmd(self.rs.cmd_test, a)
        self.assertIn("can read and write", r.message)
        r = self.run_cmd(self.rs.cmd_test, dict(a, branch="nope"))
        self.assertIn("does not exist yet", r.message)

    def test_a_missing_repository_is_explained(self):
        r = self.run_cmd(self.rs.cmd_test, self.machine("A", repo="file://" + os.path.join(self.root, "nothing.git")))
        self.assertEqual(r.level, "error")
        self.assertIn("not found", r.message)

    def test_unsafe_input_is_refused(self):
        a = self.machine("A")
        self.first_push(a)
        for over in ({"file": "../outside.py"}, {"file": "/etc/passwd"}, {"branch": "--upload-pack=x"},
                     {"branch": "a b"}, {"repo": "-oProxyCommand=x"}, {"repo": ""}):
            r = self.run_cmd(self.rs.cmd_pull, dict(a, **over))
            self.assertEqual(r.level, "error", over)

    def test_a_folder_that_is_not_a_git_copy_is_left_alone(self):
        a = self.machine("A")
        os.makedirs(a["shared"])
        with open(os.path.join(a["shared"], "mine.txt"), "w") as f:
            f.write("keep me")
        r = self.run_cmd(self.rs.cmd_pull, a)
        self.assertEqual(r.level, "error")
        self.assertTrue(os.path.isfile(os.path.join(a["shared"], "mine.txt")))
        self.assertEqual(r.as_dict()["blocked_folder"], a["shared"])    # the window offers to move it

    def test_move_aside_renames_the_folder_and_then_the_copy_works(self):
        a, b = self.machine("A"), self.machine("B")
        self.first_push(b)
        os.makedirs(a["shared"])
        with open(os.path.join(a["shared"], "mine.txt"), "w") as f:
            f.write("keep me")
        self.assertEqual(self.run_cmd(self.rs.cmd_move_aside, a, False).level, "error")   # needs --yes
        self.assertTrue(os.path.isdir(a["shared"]))
        r = self.run_cmd(self.rs.cmd_move_aside, a, True)
        self.assertEqual(r.level, "ok", r.message)
        moved = r.as_dict()["moved_to"]
        self.assertTrue(moved.startswith(a["shared"] + ".old-"))
        with open(os.path.join(moved, "mine.txt")) as f:
            self.assertEqual(f.read(), "keep me")                  # nothing was deleted
        self.assertFalse(os.path.exists(a["shared"]))
        self.assertEqual(self.run_cmd(self.rs.cmd_pull, a).level, "ok")
        self.assertTrue(os.path.isfile(self.rules(a)))

    def test_move_aside_never_touches_a_real_copy(self):
        a = self.machine("A")
        self.first_push(a)
        r = self.run_cmd(self.rs.cmd_move_aside, a, True)
        self.assertEqual(r.level, "ok")
        self.assertNotIn("moved_to", r.as_dict())
        self.assertTrue(os.path.isdir(os.path.join(a["shared"], ".git")))

    def test_two_moves_in_the_same_second_do_not_clash(self):
        a = self.machine("A")
        names = set()
        with mock.patch.object(self.rs.time, "strftime", return_value="20260101-000000"):
            for _ in range(2):
                os.makedirs(a["shared"])
                names.add(self.run_cmd(self.rs.cmd_move_aside, a, True).as_dict()["moved_to"])
        self.assertEqual(len(names), 2)


class Explanations(unittest.TestCase):
    """git's complaints become plain sentences that say what to do."""

    @classmethod
    def setUpClass(cls):
        cls.rs = helpers.load("rules_sync.py")
        cls.cfg = {"repo": "git@gitlab.example.com:me/rules.git"}

    def test_unknown_host(self):
        msg = self.rs.explain(self.cfg, "Host key verification failed.")
        self.assertIn("ssh -T git@gitlab.example.com", msg)

    def test_key_not_accepted(self):
        msg = self.rs.explain(self.cfg, "git@gitlab.example.com: Permission denied (publickey).")
        self.assertIn("did not accept your ssh key", msg)

    def test_no_such_repository(self):
        self.assertIn("not found", self.rs.explain(self.cfg, "ERROR: Repository not found."))

    def test_no_network(self):
        self.assertIn("Cannot reach gitlab.example.com",
                      self.rs.explain(self.cfg, "ssh: Could not resolve hostname gitlab.example.com"))

    def test_a_login_prompt_points_at_ssh_addresses(self):
        cfg = {"repo": "https://github.com/me/rules.git"}
        self.assertIn("ssh address", self.rs.explain(cfg, "fatal: could not read Username"))

    def test_the_host_is_found_in_every_kind_of_address(self):
        for url in ("git@github.com:me/r.git", "ssh://git@github.com/me/r.git", "https://github.com/me/r.git"):
            self.assertEqual(self.rs.host_of(url), "github.com", url)

    def test_the_key_file_is_used_alone_and_prompts_are_off(self):
        env = self.rs.git_env({"key": "/home/me/.ssh/rules key"})
        self.assertIn("-i '/home/me/.ssh/rules key'", env["GIT_SSH_COMMAND"])
        self.assertIn("IdentitiesOnly=yes", env["GIT_SSH_COMMAND"])
        self.assertIn("BatchMode=yes", env["GIT_SSH_COMMAND"])
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")


if __name__ == "__main__":
    unittest.main()
