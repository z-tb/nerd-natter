"""Obvious things about the project as a whole: files parse, versions match, nn-ctl behaves."""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers

APPLET = helpers.path("applet/nerd-natter@z-tb")
BASH = shutil.which("bash")   # found now, so tests can change PATH later


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return f.read()


def ctl(*args, env=None, home=None):
    e = dict(os.environ, **(env or {}))
    e["HOME"] = home
    e["XDG_CONFIG_HOME"] = os.path.join(home, ".config")
    e["XDG_RUNTIME_DIR"] = os.path.join(home, "run")
    for k in [k for k in e if k.startswith("NN_") and k not in (env or {})]:
        del e[k]
    return subprocess.run([BASH, helpers.path("nn-ctl")] + list(args), env=e,
                          capture_output=True, text=True, timeout=30)


class FilesAreValid(unittest.TestCase):
    def test_shell_scripts_parse(self):
        for name in ("nn-ctl", "install.sh"):
            r = subprocess.run(["bash", "-n", helpers.path(name)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, name + ": " + r.stderr)

    def test_python_files_compile(self):
        for name in ("nn_server.py", "nn_watch.py", "nn-config.py", "rules_sync.py",
                     "applet/nerd-natter@z-tb/rules-editor.py"):
            compile(read(helpers.path(name)), name, "exec")

    def test_applet_json_is_valid(self):
        for name in ("metadata.json", "settings-schema.json"):
            json.loads(read(APPLET, name))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_applet_javascript_parses(self):
        r = subprocess.run(["node", "--check", os.path.join(APPLET, "applet.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_applet_icons_exist(self):
        js = read(APPLET, "applet.js")
        for name in re.findall(r"'(nn-[a-z-]+)'", js):
            if name.endswith("symbolic"):
                self.assertTrue(os.path.exists(os.path.join(APPLET, "icons", name + ".svg")), name)

    def test_every_applet_setting_is_in_the_schema(self):
        js = read(APPLET, "applet.js")
        schema = json.loads(read(APPLET, "settings-schema.json"))
        for key in re.findall(r"settings\.bind\('([a-z-]+)'", js):
            self.assertIn(key, schema, "applet uses a setting the schema does not define: " + key)

    def test_no_machine_specific_paths(self):
        for name in ("nn-ctl", "install.sh", "Makefile", "README.md", "nn_server.py", "nn_watch.py", "nn-config.py",
                     "rules_sync.py", "applet/nerd-natter@z-tb/rules-editor.py"):
            text = read(helpers.path(name))
            for bad in ("/mnt/nerd", "usertm", "/home/claude"):
                self.assertNotIn(bad, text, name)

    def test_the_applet_shows_the_project_version(self):
        version = read(helpers.path("VERSION")).strip()
        self.assertEqual(json.loads(read(APPLET, "metadata.json"))["version"], version,
                         "run ./nn-ctl sync-version (make build and make install do this)")


class Controller(unittest.TestCase):
    def setUp(self):
        self.tmp = helpers.tempdir()
        self.addCleanup(self.tmp.cleanup)
        self.home = self.tmp.name

    def test_set_and_get(self):
        ctl("set", "BEEP_LEAD", "0.5", home=self.home)
        self.assertEqual(ctl("get", "BEEP_LEAD", home=self.home).stdout.strip(), "0.5")

    def test_environment_beats_settings_file(self):
        ctl("set", "BEEP_LEAD", "0.5", home=self.home)
        r = ctl("get", "BEEP_LEAD", env={"BEEP_LEAD": "0.9"}, home=self.home)
        self.assertEqual(r.stdout.strip(), "0.9")

    def test_defaults_are_generic(self):
        vosk = ctl("get", "VOSK_DIR", home=self.home).stdout.strip()
        self.assertEqual(vosk, os.path.join(self.home, ".local/share/vosk-models"))

    def test_unknown_setting_is_an_error(self):
        self.assertNotEqual(ctl("get", "NOPE", home=self.home).returncode, 0)

    def test_old_settings_are_carried_over(self):
        old = os.path.join(self.home, ".config/nerd-dictation-ptt")
        os.makedirs(old)
        with open(os.path.join(old, "config.env"), "w") as f:
            f.write("RUN_MODE=venv\nPTT_LIVE=1\nND_CONFIG=/x/nd-config.py\n")
        self.assertEqual(ctl("get", "RUN_MODE", home=self.home).stdout.strip(), "venv")
        self.assertEqual(ctl("get", "NN_LIVE", home=self.home).stdout.strip(), "1")
        self.assertEqual(ctl("get", "NN_CONFIG", home=self.home).stdout.strip(), "/x/nn-config.py")

    def test_rules_file_is_created_once(self):
        first = ctl("rules", home=self.home).stdout.strip()
        self.assertTrue(first.endswith("nerd-natter/user-rules.py"))
        with open(first, "a") as f:
            f.write("# mine\n")
        ctl("rules", home=self.home)
        self.assertIn("# mine", read(first))

    def test_docker_container_has_no_network(self):
        nd = os.path.join(self.home, "nd"); model = os.path.join(self.home, "m")
        os.makedirs(os.path.join(model, "conf")); os.makedirs(nd)
        helpers.fake_command(nd, "nerd-dictation")
        for k, v in (("RUN_MODE", "docker"), ("NERD_DIR", nd), ("MODEL_DIR", model)):
            ctl("set", k, v, home=self.home)
        r = ctl("start", env={"NN_DRYRUN": "1", "SSH_AUTH_SOCK": "/tmp/agent"}, home=self.home)
        out = r.stdout + r.stderr
        self.assertIn("--network none", out)
        self.assertNotIn(" -p ", out)              # no published port
        self.assertNotIn("/tmp/agent", out)        # the SSH agent is not handed to the container

    def test_an_old_rules_file_setting_is_pointed_out(self):
        nd = os.path.join(self.home, "nd"); model = os.path.join(self.home, "m")
        os.makedirs(os.path.join(model, "conf")); os.makedirs(nd)
        helpers.fake_command(nd, "nerd-dictation")
        old = os.path.join(self.home, "old-nn-config.py")
        with open(old, "w") as f:
            f.write("# an older copy\n")
        for k, v in (("RUN_MODE", "docker"), ("NERD_DIR", nd), ("MODEL_DIR", model), ("NN_CONFIG", old)):
            ctl("set", k, v, home=self.home)
        r = ctl("start", env={"NN_DRYRUN": "1"}, home=self.home)
        self.assertIn("not the nn-config.py in this project", r.stdout + r.stderr)
        ctl("set", "NN_CONFIG", "", home=self.home)
        r = ctl("start", env={"NN_DRYRUN": "1"}, home=self.home)
        self.assertNotIn("not the nn-config.py in this project", r.stdout + r.stderr)

    def test_default_mode_reaches_the_container_and_the_panel_icon(self):
        nd = os.path.join(self.home, "nd"); model = os.path.join(self.home, "m")
        os.makedirs(os.path.join(model, "conf")); os.makedirs(nd)
        helpers.fake_command(nd, "nerd-dictation")
        for k, v in (("RUN_MODE", "docker"), ("NERD_DIR", nd), ("MODEL_DIR", model), ("NN_DEFAULT_MODE", "command")):
            ctl("set", k, v, home=self.home)
        r = ctl("start", env={"NN_DRYRUN": "1"}, home=self.home)
        self.assertIn("NN_DEFAULT_MODE=command", r.stdout + r.stderr)
        with open(os.path.join(self.home, "run", "nerd-natter", "mode")) as f:
            self.assertEqual(f.read().strip(), "shell default")

    def test_detect_reports_the_window_class_and_mode(self):
        bin_ = os.path.join(self.home, "bin")
        os.makedirs(bin_)
        helpers.fake_command(bin_, "xdotool", output="Gnome-terminal")
        r = ctl("detect", "0", env={"PATH": bin_ + ":" + os.environ["PATH"]}, home=self.home)
        self.assertIn('window class is "gnome-terminal"', r.stdout)
        self.assertIn("command auto", r.stdout)

    def test_detect_says_when_xdotool_is_missing(self):
        # a PATH with every normal program except xdotool, whatever is installed here
        farm = os.path.join(self.home, "farm")
        os.makedirs(farm)
        for folder in os.environ["PATH"].split(os.pathsep):
            if not os.path.isdir(folder):
                continue
            for name in os.listdir(folder):
                link = os.path.join(farm, name)
                if name != "xdotool" and not os.path.lexists(link):
                    os.symlink(os.path.join(folder, name), link)
        r = ctl("detect", "0", env={"PATH": farm}, home=self.home)
        self.assertIn("xdotool is NOT installed", r.stdout)

    def test_version_command(self):
        self.assertEqual(ctl("version", home=self.home).stdout.strip(), read(helpers.path("VERSION")).strip())


class Installer(unittest.TestCase):
    def test_help_works(self):
        r = subprocess.run(["bash", helpers.path("install.sh"), "--help"], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertIn("--mode", r.stdout)

    def test_bad_mode_is_refused(self):
        r = subprocess.run(["bash", helpers.path("install.sh"), "--mode", "nonsense", "--yes"],
                           capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()


class InstallApplet(unittest.TestCase):
    """make install and install.sh both run `nn-ctl install-applet`: try it in an empty home."""

    def test_install_then_uninstall(self):
        with helpers.tempdir() as home:
            os.makedirs(os.path.join(home, "run"))
            r = ctl("install-applet", home=home)
            self.assertEqual(r.returncode, 0, r.stderr)
            applet = os.path.join(home, ".local/share/cinnamon/applets/nerd-natter@z-tb")
            self.assertTrue(os.path.islink(applet))
            self.assertEqual(os.path.realpath(applet), os.path.realpath(helpers.path("applet/nerd-natter@z-tb")))
            self.assertIn("PROJECT_DIR=" + helpers.ROOT, read(home, ".config/nerd-natter/config.env"))
            self.assertIn("nn-ctl' start", read(home, ".local/share/applications/nerd-natter.desktop"))
            r = ctl("uninstall-applet", home=home)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(os.path.lexists(applet))
            self.assertTrue(os.path.exists(os.path.join(home, ".config/nerd-natter/config.env")))   # settings stay


class SetMode(unittest.TestCase):
    """The panel menu runs `nn-ctl set-mode`: it must save the setting and write the mode file."""

    def test_set_mode_saves_and_tells_the_service(self):
        with helpers.tempdir() as home:
            state = os.path.join(home, "run", "nerd-natter", "mode")
            for mode, written in (("command", "shell default"), ("text", "prose default"), ("auto", "")):
                r = ctl("set-mode", mode, home=home)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(read(state), written, mode)
                self.assertIn("NN_DEFAULT_MODE=" + mode, read(home, ".config/nerd-natter/config.env"))

    def test_set_mode_rejects_nonsense(self):
        with helpers.tempdir() as home:
            self.assertNotEqual(ctl("set-mode", "banana", home=home).returncode, 0)


class BuiltInSounds(unittest.TestCase):
    """The sound styles offered in Configure: every one must exist and be short enough."""

    SOUNDS = helpers.path("applet/nerd-natter@z-tb/sounds")

    def styles_in_the_applet(self):
        import re
        with open(helpers.path("applet/nerd-natter@z-tb/applet.js")) as f:
            return re.search(r"BUILTIN_SOUNDS = \[(.*?)\]", f.read()).group(1).replace("'", "").replace(" ", "").split(",")

    def test_five_styles_and_the_settings_list_matches(self):
        import json
        styles = self.styles_in_the_applet()
        self.assertEqual(len(styles), 5)
        with open(helpers.path("applet/nerd-natter@z-tb/settings-schema.json")) as f:
            offered = list(json.load(f)["sound-style"]["options"].values())
        self.assertEqual(sorted(offered), sorted(styles))
        self.assertIn(json.load(open(helpers.path("applet/nerd-natter@z-tb/settings-schema.json")))["sound-style"]["default"], styles)

    def test_every_sound_is_a_short_mono_wav(self):
        import wave
        for style in self.styles_in_the_applet():
            for name in ("on", "off"):
                path = os.path.join(self.SOUNDS, style, name + ".wav")
                with wave.open(path) as w:
                    seconds = w.getnframes() / w.getframerate()
                    self.assertEqual((w.getnchannels(), w.getsampwidth()), (1, 2), path)
                    # the microphone stays closed for 0.35 s after the start sound begins
                    self.assertLess(seconds, 0.32, path)
                    self.assertGreater(seconds, 0.03, path)

    def test_the_reminder_tick_is_shared(self):
        self.assertTrue(os.path.isfile(os.path.join(self.SOUNDS, "remind.wav")))


class SharedRulesSettings(unittest.TestCase):
    """The Configure items and the menu for sharing rules through git."""

    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(read(APPLET, "settings-schema.json"))
        cls.js = read(APPLET, "applet.js")

    def test_the_settings_exist_with_sensible_defaults(self):
        self.assertEqual(self.schema["rules-git"]["type"], "switch")
        self.assertFalse(self.schema["rules-git"]["default"])
        self.assertEqual(self.schema["rules-git"]["description"], "Enable shared rules (git)")
        self.assertEqual(self.schema["rules-file"]["default"], "user-rules.py")
        for key in ("rules-repo", "rules-branch", "rules-file", "rules-key"):
            self.assertEqual(self.schema[key]["dependency"], "rules-git", key)   # grayed out until enabled

    def test_every_dependency_is_a_switch_that_exists(self):
        for key, item in self.schema.items():
            dep = item.get("dependency") if isinstance(item, dict) else None
            if dep:
                self.assertEqual(self.schema[dep.lstrip("!")]["type"], "switch", key)

    def test_every_key_in_the_layout_is_defined(self):
        for name, part in self.schema["layout"].items():
            if isinstance(part, dict):
                for key in part.get("keys", []):
                    self.assertIn(key, self.schema, "%s lists a setting that is not defined: %s" % (name, key))

    def test_the_menu_has_one_edit_item_and_no_help_item(self):
        self.assertIn("'Edit rules...'", self.js)
        for gone in ("Help and website", "Edit nn-config.py", "Edit my own rules"):
            self.assertNotIn(gone, self.js)
        self.assertFalse(os.path.exists(os.path.join(APPLET, "about.py")))
        self.assertTrue(os.path.exists(os.path.join(APPLET, "rules-editor.py")))

    def test_a_rules_window_that_cannot_start_says_why(self):
        self.assertIn("The rules window could not start", self.js)
        self.assertIn("STDERR_PIPE", self.js[self.js.index("_editRules() {"):])

    def test_the_applet_binds_and_saves_the_settings(self):
        for key, prop, env in (("rules-git", "rulesGit", "NN_RULES_GIT"), ("rules-repo", "rulesRepo", "NN_RULES_REPO"),
                               ("rules-branch", "rulesBranch", "NN_RULES_BRANCH"),
                               ("rules-file", "rulesFile", "NN_RULES_FILE"), ("rules-key", "rulesKey", "NN_RULES_KEY")):
            self.assertIn("['%s', '%s']" % (key, prop), self.js)
            self.assertIn(env, self.js)

    def test_nn_ctl_knows_the_settings(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(ctl("get", "NN_RULES_GIT", home=home).stdout.strip(), "0")
            self.assertEqual(ctl("get", "NN_RULES_FILE", home=home).stdout.strip(), "user-rules.py")
            self.assertEqual(ctl("get", "NN_RULES_BRANCH", home=home).stdout.strip(), "")

    def test_rules_can_be_created_at_a_named_place(self):
        with tempfile.TemporaryDirectory() as home:
            target = os.path.join(home, "somewhere", "voice.py")
            r = ctl("rules", target, home=home)
            self.assertEqual(r.stdout.strip(), target)
            self.assertIn("Your own typing rules", read(target))
            before = read(target)
            ctl("rules", target, home=home)
            self.assertEqual(read(target), before)               # never overwritten

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_rules_sync_runs_through_nn_ctl_with_the_saved_settings(self):
        with tempfile.TemporaryDirectory() as root:
            home = os.path.join(root, "home")
            remote = os.path.join(root, "remote.git")
            os.makedirs(os.path.join(home, ".config", "nerd-natter"))
            subprocess.run(["git", "init", "-q", "--bare", remote], check=True)
            with open(os.path.join(home, ".config", "nerd-natter", "config.env"), "w") as f:
                f.write("NN_RULES_GIT=1\nNN_RULES_REPO=file://%s\nNN_RULES_BRANCH=work\n" % remote)
            env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "USER": "tester"}
            r = ctl("rules-sync", "push", "--json", home=home, env=env)
            result = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertEqual(result["level"], "ok", r.stdout + r.stderr)
            self.assertIn("branch work", result["message"])
            self.assertTrue(os.path.isfile(os.path.join(home, ".config", "nerd-natter", "shared", "user-rules.py")))
            heads = subprocess.run(["git", "branch"], cwd=remote, capture_output=True, text=True).stdout
            self.assertIn("work", heads)
            r = ctl("rules-sync", "status", "--json", home=home, env=env)
            self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["level"], "ok")
