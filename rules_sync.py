#!/usr/bin/env python3
"""Share your typing rules through git: the git half of "Edit rules" (run by nn-ctl rules-sync).

Runs on your computer, never in the container (the container has no network). It keeps a
clone of your rules repository in ~/.config/nerd-natter/shared/, which the service reads as the
shared rules. Your own local rules file (user-rules.py) is never touched or sent anywhere.

    nn-ctl rules-sync test       can this computer reach and use the repository?
    nn-ctl rules-sync pull       get the newest shared rules
    nn-ctl rules-sync push       send your changes (merges first when another computer pushed)
    nn-ctl rules-sync status     what state the shared copy is in (no network needed)
    nn-ctl rules-sync path       where the shared rules file is on this computer
    nn-ctl rules-sync check FILE is this a valid rules file (a Python syntax check)
    nn-ctl rules-sync reset --yes  throw away your changes and use the repository's version
                                 (the dialog calls this "Discard my changes")
    nn-ctl rules-sync move-aside --yes  rename a shared/ folder that is not a git copy
                                 (the dialog offers this when it is in the way)

Settings come from the environment, which nn-ctl fills in from config.env:
    NN_RULES_REPO    the repository address, for example git@github.com:you/rules.git
    NN_RULES_BRANCH  the branch to use (empty = the repository's own default branch)
    NN_RULES_FILE    the file inside the repository (default user-rules.py)
    NN_RULES_KEY     an ssh key file to use for this repository (empty = your normal ssh setup)
    NN_RULES_DIR     the folder that holds user-rules.py and shared/ (default ~/.config/nerd-natter)
    NN_CTL           the path to nn-ctl (used to create the starter template)

Add --json to get one line of JSON for programs: {"level", "message", "details", ...}.
The level is "ok", "warn" or "error". The exit code is 0, 2 or 1 to match.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

TIMEOUT = 60        # seconds for any git command that talks to the server
LEVEL_EXIT = {"ok": 0, "warn": 2, "error": 1}


class Result(Exception):
    """Stops the work and reports: level is ok, warn or error."""

    def __init__(self, level, message, details="", **extra):
        super().__init__(message)
        self.level, self.message, self.details, self.extra = level, message, details, extra

    def as_dict(self):
        out = {"level": self.level, "message": self.message, "details": self.details}
        out.update(self.extra)
        return out


def settings():
    folder = os.environ.get("NN_RULES_DIR") or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "nerd-natter")
    return {
        "repo": (os.environ.get("NN_RULES_REPO") or "").strip(),
        "branch": (os.environ.get("NN_RULES_BRANCH") or "").strip(),
        "file": (os.environ.get("NN_RULES_FILE") or "").strip() or "user-rules.py",
        "key": (os.environ.get("NN_RULES_KEY") or "").strip(),
        "folder": folder,
        "shared": os.path.join(folder, "shared"),
        "ctl": os.environ.get("NN_CTL") or "",
    }


def rules_file(cfg):
    """The shared rules file inside the clone. It can never point outside the clone."""
    name = cfg["file"]
    path = os.path.normpath(os.path.join(cfg["shared"], name))
    if os.path.isabs(name) or not path.startswith(cfg["shared"] + os.sep):
        raise Result("error", "The file in the repository must be a path inside the repository, "
                              "such as user-rules.py, not '%s'." % name)
    return path


# --- running git -----------------------------------------------------------------------

def git_env(cfg):
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"                       # fail instead of waiting for a password
    env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh:git"       # no exotic transports
    ssh = env.get("GIT_SSH_COMMAND") or "ssh"
    ssh += " -o BatchMode=yes"                             # fail instead of asking questions
    if cfg["key"]:
        ssh += " -i %s -o IdentitiesOnly=yes" % shell_quote(os.path.expanduser(cfg["key"]))
    env["GIT_SSH_COMMAND"] = ssh
    env["LC_ALL"] = "C"                                    # so the messages below can be recognised
    return env


def shell_quote(text):
    return "'" + text.replace("'", "'\\''") + "'"


def git(cfg, *args, cwd=None, timeout=TIMEOUT):
    """Run git. Returns (exit code, output). Never raises for a failing git."""
    cmd = ["git", "-c", "protocol.ext.allow=never", *args]
    try:
        done = subprocess.run(cmd, cwd=cwd, env=git_env(cfg), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    except FileNotFoundError:
        raise Result("error", "git is not installed on this computer. Install it (for example: "
                              "sudo apt install git) and try again.")
    except subprocess.TimeoutExpired:
        raise Result("error", "The server did not answer in %d seconds. Check your network and "
                              "the repository address." % timeout)
    out = done.stdout.decode("utf-8", "replace")
    if done.returncode == 0:        # git's harmless chatter about a first push to an empty repository
        out = "\n".join(ln for ln in out.splitlines()
                        if not ln.startswith(("fatal: expected 'acknowledgments'", "warning: push negotiation failed")))
    return done.returncode, out.strip()


def host_of(repo):
    m = re.match(r"^(?:\w+://)?(?:[^@/]+@)?([^:/]+)", repo)
    return m.group(1) if m else "the server"


def explain(cfg, output):
    """Turn git's complaint into a plain sentence that says what to do."""
    host = host_of(cfg["repo"])
    low = output.lower()
    if "ssh: not found" in low or "ssh: command not found" in low:
        return "The ssh program is missing. Install it (sudo apt install openssh-client) and try again."
    if "host key verification failed" in low:
        return ("This computer does not know %s yet. Run  ssh -T git@%s  once in a terminal, "
                "answer yes, and try again." % (host, host))
    if "permission denied (publickey" in low or "permission to " in low and "denied" in low:
        return ("%s did not accept your ssh key. Add your public key to your account (or to the "
                "repository as a deploy key with write access), or choose another key file in "
                "Configure." % host)
    if "repository not found" in low or "does not appear to be a git repository" in low \
            or "not found" in low and "repository" in low:
        return ("The repository was not found, or you do not have access to it. Check the address "
                "and your access.")
    if "could not resolve host" in low or "network is unreachable" in low or "connection timed out" in low \
            or "connection refused" in low:
        return "Cannot reach %s. Check your network and the address." % host
    if "authentication failed" in low or "terminal prompts disabled" in low or "could not read username" in low:
        return ("The server asked for a login. For a private repository use an ssh address such as "
                "git@%s:you/rules.git." % host)
    if "would be overwritten" in low or "please commit your changes" in low:
        return "You have changes in the shared rules that are not pushed yet. Push them first."
    lines = [ln for ln in output.splitlines() if ln.strip()]
    return " ".join(lines[:2]) if lines else "git failed without saying why."


def fail(cfg, output, what):
    raise Result("error", "%s: %s" % (what, explain(cfg, output)), output)


# --- the clone -------------------------------------------------------------------------

def need_repo(cfg):
    repo = cfg["repo"]
    if not repo:
        raise Result("error", "No repository is set. Enter the address in Configure under "
                              "Enable shared rules (git).")
    if repo.startswith("-"):
        raise Result("error", "That repository address does not look right.")
    br = cfg["branch"]
    if br:
        if br.startswith("-") or not re.match(r"^[\w./-]+$", br) or ".." in br:
            raise Result("error", "'%s' is not a usable branch name." % br)


def has_clone(cfg):
    return os.path.isdir(os.path.join(cfg["shared"], ".git"))


def ensure_clone(cfg):
    need_repo(cfg)
    if has_clone(cfg):
        rc, url = git(cfg, "remote", "get-url", "origin", cwd=cfg["shared"])
        if rc == 0 and url != cfg["repo"]:
            git(cfg, "remote", "set-url", "origin", cfg["repo"], cwd=cfg["shared"])
        return
    if os.path.exists(cfg["shared"]) and os.listdir(cfg["shared"]):
        raise Result("error", "The folder %s already exists and is not a git copy. Move it aside "
                              "and try again." % cfg["shared"],
                     "Run: nn-ctl rules-sync move-aside --yes", blocked_folder=cfg["shared"])
    os.makedirs(cfg["folder"], exist_ok=True)
    rc, out = git(cfg, "clone", "--", cfg["repo"], cfg["shared"])
    if rc != 0:
        fail(cfg, out, "Could not copy the repository")


def current_branch(cfg):
    rc, out = git(cfg, "symbolic-ref", "--short", "-q", "HEAD", cwd=cfg["shared"])
    return out if rc == 0 else ""


def remote_has(cfg, branch):
    rc, _ = git(cfg, "rev-parse", "--verify", "-q", "refs/remotes/origin/%s" % branch, cwd=cfg["shared"])
    return rc == 0


def changed_files(cfg):
    rc, out = git(cfg, "status", "--porcelain", cwd=cfg["shared"])
    return [ln for ln in out.splitlines() if ln.strip()] if rc == 0 else []


def count_ahead_behind(cfg, branch):
    if not remote_has(cfg, branch):
        # the branch is not on the server yet: count the commits that no server branch has
        rc, out = git(cfg, "rev-list", "--count", "HEAD", "--not", "--remotes", cwd=cfg["shared"])
        return (int(out) if rc == 0 and out.isdigit() else 0), 0
    rc, out = git(cfg, "rev-list", "--left-right", "--count", "HEAD...origin/%s" % branch, cwd=cfg["shared"])
    parts = out.split()
    return (int(parts[0]), int(parts[1])) if rc == 0 and len(parts) == 2 else (0, 0)


def fetch(cfg):
    rc, out = git(cfg, "fetch", "--prune", "origin", cwd=cfg["shared"])
    if rc != 0:
        fail(cfg, out, "Could not reach the repository")
    git(cfg, "remote", "set-head", "origin", "-a", cwd=cfg["shared"])    # learn the default branch


def select_branch(cfg):
    """Make the clone use the branch from Configure (the repository default when it is empty).
    A branch that does not exist yet is started from where the clone is now; the first push
    creates it on the server."""
    want = cfg["branch"]
    now = current_branch(cfg)
    if not want:                    # empty = the repository's own default branch
        rc, out = git(cfg, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD", cwd=cfg["shared"])
        want = out.split("/", 1)[1] if rc == 0 and "/" in out else now
    if want == now:
        return now
    if changed_files(cfg) or count_ahead_behind(cfg, now)[0]:
        raise Result("error", "You have shared rules changes that are not pushed yet, so the "
                              "branch cannot be changed. Push them first (or discard them with: "
                              "nn-ctl rules-sync reset --yes).")
    if remote_has(cfg, want):
        rc, out = git(cfg, "checkout", "-B", want, "--track", "origin/%s" % want, cwd=cfg["shared"])
    else:
        rc, out = git(cfg, "checkout", "-B", want, cwd=cfg["shared"])
    if rc != 0:
        fail(cfg, out, "Could not switch to the branch '%s'" % want)
    return want


def hostname():
    return socket.gethostname() or "this computer"


# --- checking a file -------------------------------------------------------------------

def check_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            source = f.read()
    except OSError as e:
        raise Result("error", "Could not read %s: %s" % (path, e.strerror or e))
    try:
        compile(source, path, "exec")
    except SyntaxError as e:
        where = "line %d" % e.lineno if e.lineno else "the file"
        raise Result("error", "There is a mistake in %s: %s" % (where, e.msg), "", line=e.lineno or 0)
    return Result("ok", "The rules file looks fine.")


# --- the commands ----------------------------------------------------------------------

def cmd_path(cfg):
    """Where the shared rules file is (used by the Edit rules window). Needs no repository."""
    path = rules_file(cfg)
    return Result("ok", path, path=path, cloned=has_clone(cfg), file_exists=os.path.isfile(path))


def cmd_status(cfg):
    need_repo(cfg)
    if not has_clone(cfg):
        return Result("warn", "Not copied yet. Pull to get the shared rules, or Push to create them.",
                      cloned=False)
    branch = current_branch(cfg)
    ahead, behind = count_ahead_behind(cfg, branch)
    dirty = len(changed_files(cfg))
    exists = os.path.isfile(rules_file(cfg))
    bits = []
    if dirty:
        bits.append("%d change%s not pushed" % (dirty, "" if dirty == 1 else "s"))
    if ahead:
        bits.append("%d saved change%s not pushed" % (ahead, "" if ahead == 1 else "s"))
    if behind:
        bits.append("%d newer on the server (since the last pull)" % behind)
    if not exists:
        bits.append("no %s yet" % cfg["file"])
    msg = "Shared rules, branch %s%s" % (branch or "(none)", ": " + ", ".join(bits) if bits else ": up to date")
    return Result("warn" if (dirty or ahead or not exists) else "ok", msg, cloned=True, branch=branch,
                  changed=dirty, ahead=ahead, behind=behind, file_exists=exists)


def cmd_test(cfg):
    need_repo(cfg)
    rc, out = git(cfg, "ls-remote", "--heads", "--", cfg["repo"])
    if rc != 0:
        fail(cfg, out, "Cannot use the repository")
    heads = [ln.split("refs/heads/", 1)[1] for ln in out.splitlines() if "refs/heads/" in ln]
    where = "the repository has %d branch%s" % (len(heads), "" if len(heads) == 1 else "es") if heads \
        else "the repository is empty"
    want = cfg["branch"]
    note = ""
    if want and heads and want not in heads:
        note = " The branch '%s' does not exist yet; your first Push creates it." % want
    if has_clone(cfg) and current_branch(cfg):
        rc, out = git(cfg, "push", "--dry-run", "origin", "HEAD:refs/heads/%s" % (want or current_branch(cfg)),
                      cwd=cfg["shared"])
        if rc != 0 and explain(cfg, out).startswith(host_of(cfg["repo"]) + " did not accept"):
            raise Result("warn", "Can read, but not write: %s" % explain(cfg, out), out)
        if rc == 0:
            return Result("ok", "Connected: can read and write (%s).%s" % (where, note))
    return Result("ok", "Connected: can read (%s). Write access is checked by your first Push.%s" % (where, note))


def cmd_pull(cfg):
    ensure_clone(cfg)
    fetch(cfg)
    branch = select_branch(cfg)
    if not branch:
        branch = current_branch(cfg)
    unpushed = Result("warn", "You have changes that are not pushed yet. Push them first; Push "
                              "merges them with the newer shared rules.")
    if changed_files(cfg):
        raise unpushed
    if not remote_has(cfg, branch):
        raise Result("warn", "Nothing to pull yet: the branch '%s' is not on the server. Push to "
                             "create it." % branch)
    ahead, behind = count_ahead_behind(cfg, branch)
    if ahead:
        raise unpushed
    rc, out = git(cfg, "merge", "--ff-only", "origin/%s" % branch, cwd=cfg["shared"])
    if rc != 0:
        fail(cfg, out, "Could not update")
    if not os.path.isfile(rules_file(cfg)):
        raise Result("warn", "Pulled, but the repository has no %s on branch %s yet. Edit the Shared "
                             "tab and Push to create it." % (cfg["file"], branch), out)
    if behind:
        return Result("ok", "Pulled %d new change%s from branch %s." % (behind, "" if behind == 1 else "s", branch), out)
    return Result("ok", "Already up to date (branch %s)." % branch, out)


def start_template(cfg, path):
    ctl = cfg["ctl"]
    if not ctl or not os.path.isfile(ctl):
        raise Result("error", "Cannot create the starter rules file here (run this through nn-ctl).")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    done = subprocess.run([ctl, "rules", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0 or not os.path.isfile(path):
        raise Result("error", "Could not create %s." % path, done.stderr.decode("utf-8", "replace"))


def commit_identity(cfg):
    """git refuses to commit without a name and address. Give it one only if you have none."""
    args = []
    for key, fallback in (("user.name", os.environ.get("USER") or "nerd-natter"),
                          ("user.email", "%s@%s" % (os.environ.get("USER") or "nerd-natter", hostname()))):
        rc, out = git(cfg, "config", key, cwd=cfg["shared"])
        if rc != 0 or not out:
            args += ["-c", "%s=%s" % (key, fallback)]
    return args


def cmd_push(cfg):
    ensure_clone(cfg)
    fetch(cfg)
    branch = select_branch(cfg) or current_branch(cfg)
    if not branch:
        branch = cfg["branch"] or "main"
        rc, out = git(cfg, "checkout", "-B", branch, cwd=cfg["shared"])      # an empty repository
        if rc != 0:
            fail(cfg, out, "Could not start the branch '%s'" % branch)
    path = rules_file(cfg)
    made = False
    if not os.path.isfile(path):
        start_template(cfg, path)
        made = True
    check_file(path)                                         # never share a broken file
    rel = os.path.relpath(path, cfg["shared"])
    rc, out = git(cfg, "add", "--", rel, cwd=cfg["shared"])
    if rc != 0:
        fail(cfg, out, "Could not stage the rules file")
    rc, out = git(cfg, "diff", "--cached", "--quiet", cwd=cfg["shared"])
    if rc == 1:
        rc, out = git(cfg, *commit_identity(cfg), "commit", "-m", "Update rules from %s" % hostname(),
                      cwd=cfg["shared"])
        if rc != 0:
            fail(cfg, out, "Could not save the change")
    ahead, behind = count_ahead_behind(cfg, branch)
    if ahead == 0:
        if behind:
            raise Result("warn", "Nothing to push, and the server has newer rules. Press Pull to get them.")
        return Result("ok", "Nothing to push: the shared rules are already up to date (branch %s)." % branch)
    if remote_has(cfg, branch) and behind:
        rc, out = git(cfg, *commit_identity(cfg), "rebase", "origin/%s" % branch, cwd=cfg["shared"])
        if rc != 0:
            git(cfg, "rebase", "--abort", cwd=cfg["shared"])
            mine = os.path.join(cfg["folder"], "shared-rules-yours.py")
            try:
                shutil.copyfile(path, mine)
            except OSError:
                mine = path
            raise Result("error", "Another computer changed the same lines, so nothing was pushed. "
                                  "A copy of your version is in %s. Use 'Discard my changes' to take "
                                  "the server version, then add your edits again and Push." % mine,
                         out, conflict=True)
        ahead, _ = count_ahead_behind(cfg, branch)
    rc, out = git(cfg, "push", "-u", "origin", "HEAD:refs/heads/%s" % branch, cwd=cfg["shared"])
    if rc != 0:
        if "rejected" in out.lower() or "non-fast-forward" in out.lower():
            raise Result("error", "Another computer pushed at the same moment. Press Push again.", out)
        fail(cfg, out, "Could not push")
    n = max(ahead, 1)
    created = " It created the file %s." % cfg["file"] if made else ""
    return Result("ok", "Pushed %d change%s to branch %s.%s" % (n, "" if n == 1 else "s", branch, created), out)


def cmd_reset(cfg, yes):
    ensure_clone(cfg)
    if not yes:
        raise Result("error", "This throws away your shared rules changes and uses the version on "
                              "the server. Run it again with --yes to do it.")
    fetch(cfg)
    branch = select_branch(cfg) or current_branch(cfg)
    if not remote_has(cfg, branch):
        raise Result("error", "The branch '%s' is not on the server, so there is nothing to go back to." % branch)
    rc, out = git(cfg, "reset", "--hard", "origin/%s" % branch, cwd=cfg["shared"])
    if rc != 0:
        fail(cfg, out, "Could not reset")
    return Result("ok", "Your changes were dropped. The shared rules match the server (branch %s)." % branch, out)


def cmd_move_aside(cfg, yes):
    """Rename a shared folder that is not a git copy, so a fresh copy can be made. Nothing is deleted."""
    folder = cfg["shared"]
    if not os.path.exists(folder) or has_clone(cfg):
        return Result("ok", "Nothing to move: %s is not in the way." % folder)
    if not yes:
        raise Result("error", "This renames %s so a fresh copy can be made. Run it again with --yes "
                              "to do it." % folder)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    new, n = "%s.old-%s" % (folder, stamp), 1
    while os.path.exists(new):
        n += 1
        new = "%s.old-%s-%d" % (folder, stamp, n)
    try:
        os.rename(folder, new)
    except OSError as e:
        raise Result("error", "Could not move %s: %s" % (folder, e.strerror or e))
    return Result("ok", "Moved the old folder to %s. Nothing was deleted." % new, moved_to=new)


def main(argv):
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    cmd = args[0] if args else ""
    cfg = settings()
    try:
        if cmd == "test":
            result = cmd_test(cfg)
        elif cmd == "pull":
            result = cmd_pull(cfg)
        elif cmd == "push":
            result = cmd_push(cfg)
        elif cmd == "status":
            result = cmd_status(cfg)
        elif cmd == "path":
            result = cmd_path(cfg)
        elif cmd == "check" and len(args) == 2:
            result = check_file(args[1])
        elif cmd == "reset":
            result = cmd_reset(cfg, "--yes" in args)
        elif cmd == "move-aside":
            result = cmd_move_aside(cfg, "--yes" in args)
        else:
            print(__doc__.strip())
            return 1 if cmd else 0
    except Result as r:
        result = r
    if as_json:
        print(json.dumps(result.as_dict()))
    else:
        mark = {"ok": "OK", "warn": "WARNING", "error": "ERROR"}[result.level]
        print("%s: %s" % (mark, result.message))
        if result.details:
            print(result.details)
    return LEVEL_EXIT[result.level]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
