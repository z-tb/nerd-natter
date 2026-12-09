#!/usr/bin/env python3
"""The "Edit rules" window of the Nerd Natter applet.

Two tabs: your local rules (this computer only) and, when sharing is enabled in Configure, the
shared rules that are kept in a git repository. A status line at the bottom says what is
happening and whether it worked: a green check for success, a yellow warning, a red cross for an
error. All the git work is done by `nn-ctl rules-sync`, this window only shows it.

    python3 rules-editor.py --ctl /path/to/nn-ctl [--tab shared]
"""
import json
import os
import subprocess
import sys
import threading
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))

# (symbol, colour) for each kind of message. The colours read well on light and dark themes.
STYLE = {
    "ok": ("✅", "#2f9e44"),
    "warn": ("⚠️", "#d98a00"),
    "error": ("❌", "#e03131"),
    "busy": ("⏳", "#868e96"),
}


# --- the parts that do not need a window (these are what the tests check) -------------------

def status_markup(level, message):
    symbol, colour = STYLE.get(level, STYLE["error"])
    return '<span foreground="%s">%s  %s</span>' % (colour, symbol, escape(message))


def parse_result(stdout, stderr="", code=0):
    """The last line of JSON that rules-sync printed, or an error that explains what happened."""
    for line in reversed((stdout or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("level") in ("ok", "warn", "error"):
                data.setdefault("message", "")
                data.setdefault("details", "")
                return data
    text = (stderr or stdout or "").strip()
    return {"level": "error", "message": "Something went wrong (exit code %s)." % code,
            "details": text}


def run_ctl(ctl, *args, timeout=100):
    """Run `nn-ctl <args>` and return the result as a dict (see parse_result)."""
    try:
        done = subprocess.run(["bash", ctl, *args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"level": "error", "message": "That took longer than %d seconds, so it was stopped." % timeout,
                "details": ""}
    except OSError as e:
        return {"level": "error", "message": "Could not run nn-ctl: %s" % e, "details": ""}
    return parse_result(done.stdout, done.stderr, done.returncode)


def read_settings(ctl):
    """The settings this window needs, from `nn-ctl config` (KEY=VALUE lines)."""
    out = {}
    try:
        done = subprocess.run(["bash", ctl, "config"], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return out
    for line in done.stdout.splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def local_rules_path(ctl):
    """Your own rules file; nn-ctl creates it with examples the first time."""
    done = subprocess.run(["bash", ctl, "rules"], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=30)
    path = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else ""
    return path if done.returncode == 0 and path else ""


def check_syntax(ctl, text):
    """Is this valid Python? Returns the rules-sync check result. Uses a scratch file."""
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
        f.write(text)
        name = f.name
    try:
        return run_ctl(ctl, "rules-sync", "check", name, "--json", timeout=30)
    finally:
        try:
            os.remove(name)
        except OSError:
            pass


def write_file(path, text):
    """Write the file in one step, so the service never reads half of it."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def read_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


# --- colours: the choice of dark syntax colours is remembered between runs --------------------

def prefs_path(local_rules):
    """The window's own settings file, next to your local rules."""
    return os.path.join(os.path.dirname(local_rules), "rules-editor.json") if local_rules else ""


def load_prefs(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prefs(path, prefs):
    if path:
        try:
            write_file(path, json.dumps(prefs, indent=2) + "\n")
        except OSError:
            pass                          # not being able to remember the choice is not worth a message


def is_dark(red, green, blue):
    """Is this background colour (each part 0 to 1) a dark one?"""
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue < 0.5


# --- the window ---------------------------------------------------------------------------

def main(argv, on_ready=None):
    """on_ready(window) is for the tests: it is called once the window is open."""
    ctl, tab = "", "local"
    args = list(argv)
    while args:
        a = args.pop(0)
        if a == "--ctl" and args:
            ctl = args.pop(0)
        elif a == "--tab" and args:
            tab = args.pop(0)
    if not ctl or not os.path.isfile(ctl):
        print("usage: rules-editor.py --ctl /path/to/nn-ctl [--tab shared]", file=sys.stderr)
        return 2

    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk, Pango
    except (ImportError, ValueError) as e:
        print("The rules window needs Python's GTK 3 bindings (%s). On Linux Mint: "
              "sudo apt install python3-gi gir1.2-gtk-3.0" % e, file=sys.stderr)
        return 3
    source = None
    if not os.environ.get("NN_NO_SOURCEVIEW"):
        try:
            gi.require_version("GtkSource", "4")
            from gi.repository import GtkSource
            source = GtkSource
            source.StyleSchemeManager.get_default().append_search_path(os.path.join(HERE, "styles"))
        except (ValueError, ImportError):
            source = None            # plain text box: no highlighting and no undo, but it works

    def theme_is_dark():
        """Ask the desktop theme: is the text box background dark?"""
        probe = Gtk.TextView()
        ctx = probe.get_style_context()
        for name in ("theme_base_color", "theme_bg_color"):
            found, colour = ctx.lookup_color(name)
            if found:
                return is_dark(colour.red, colour.green, colour.blue)
        settings = Gtk.Settings.get_default()
        return bool(settings.get_property("gtk-application-prefer-dark-theme")
                    or "dark" in (settings.get_property("gtk-theme-name") or "").lower())

    class Page:
        """One tab: a text box for one rules file."""

        def __init__(self, window, key, title, path, note):
            self.window, self.key, self.title, self.path = window, key, title, path
            self.disk_stamp = None
            if source:
                self.buffer = source.Buffer()
                lang = source.LanguageManager.get_default().get_language("python3") \
                    or source.LanguageManager.get_default().get_language("python")
                if lang:
                    self.buffer.set_language(lang)
                self.buffer.set_highlight_syntax(True)
                self.view = source.View.new_with_buffer(self.buffer)
                self.view.set_show_line_numbers(True)
                self.view.set_auto_indent(True)
                self.view.set_insert_spaces_instead_of_tabs(True)
                self.view.set_indent_width(4)
            else:
                self.buffer = Gtk.TextBuffer()
                self.view = Gtk.TextView.new_with_buffer(self.buffer)
            self.view.set_monospace(True)
            self.view.set_left_margin(6)
            self.view.set_right_margin(6)
            self.view.set_top_margin(4)
            self.view.set_bottom_margin(4)
            self.label = Gtk.Label(label=title)
            self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            self.path_label = Gtk.Label(label=note, xalign=0, selectable=True)
            self.path_label.get_style_context().add_class("dim-label")
            self.path_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            self.box.pack_start(self.path_label, False, False, 0)
            scroll = Gtk.ScrolledWindow()
            scroll.set_shadow_type(Gtk.ShadowType.IN)
            scroll.add(self.view)
            self.box.pack_start(scroll, True, True, 0)
            self.loading = False
            self.buffer.connect("changed", self.on_changed)

        @property
        def modified(self):
            return self.buffer.get_modified()

        def on_changed(self, _buffer):
            if not self.loading:
                self.label.set_text(self.title + (" ●" if self.modified else ""))

        def text(self):
            return self.buffer.get_text(self.buffer.get_start_iter(), self.buffer.get_end_iter(), True)

        def stamp(self):
            try:
                st = os.stat(self.path)
                return (st.st_mtime_ns, st.st_size)
            except OSError:
                return None

        def apply_colours(self, dark):
            """Pick the syntax colours that read well on a dark or a light background."""
            if not source:
                return
            manager = source.StyleSchemeManager.get_default()
            scheme = manager.get_scheme("nerd-natter-dark" if dark else "classic")
            if scheme:
                self.buffer.set_style_scheme(scheme)

        def load(self):
            self.loading = True
            self.buffer.begin_not_undoable_action() if source else None
            self.buffer.set_text(read_file(self.path))
            self.buffer.set_modified(False)
            self.buffer.end_not_undoable_action() if source else None
            self.loading = False
            self.disk_stamp = self.stamp()
            self.label.set_text(self.title)

        def changed_on_disk(self):
            return self.stamp() != self.disk_stamp

        def saved(self):
            self.buffer.set_modified(False)
            self.disk_stamp = self.stamp()
            self.label.set_text(self.title)

    class RulesWindow(Gtk.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="Edit rules")
            self.busy = False
            self.settings = read_settings(ctl)
            self.sharing = self.settings.get("NN_RULES_GIT") == "1"
            self.set_default_size(820, 600)
            icon = os.path.join(HERE, "icon.png")
            if os.path.exists(icon):
                try:
                    self.set_icon_from_file(icon)
                except GLib.Error:
                    pass
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            for side in ("start", "end", "top", "bottom"):
                getattr(outer, "set_margin_" + side)(10)
            self.add(outer)

            self.notebook = Gtk.Notebook()
            outer.pack_start(self.notebook, True, True, 0)
            self.pages = {}

            local = local_rules_path(ctl)
            self.local = Page(self, "local", "Local rules", local,
                              "%s   (this computer only, never shared)" % (local or "could not create the file"))
            self.pages["local"] = self.local
            self.notebook.append_page(self.local.box, self.local.label)
            self.local.load()

            self.shared = None
            if self.sharing:
                info = run_ctl(ctl, "rules-sync", "path", "--json", timeout=30)
                shared_path = info.get("path", "")
                self.shared = Page(self, "shared", "Shared rules (git)", shared_path,
                                   "%s   (synced through git)" % (shared_path or info.get("message", "")))
                self.pages["shared"] = self.shared
                shared_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                shared_box.pack_start(self.shared.box, True, True, 0)
                self.git_buttons = []
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                for label, tip, handler in (
                        ("Pull", "Get the newest shared rules from the repository", self.on_pull),
                        ("Push", "Send your changes to the repository. It merges with newer shared "
                                 "rules first.", self.on_push),
                        ("Test connection", "Check that this computer can use the repository", self.on_test),
                        ("Discard my changes", "Throw away your unpushed changes and use the version "
                                               "on the server", self.on_discard)):
                    b = Gtk.Button(label=label)
                    b.set_tooltip_text(tip)
                    b.connect("clicked", handler)
                    row.pack_start(b, False, False, 0)
                    self.git_buttons.append(b)
                shared_box.pack_start(row, False, False, 0)
                self.notebook.append_page(shared_box, self.shared.label)
                self.shared.load()

            # the same row of buttons for both tabs
            bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            self.save_button = Gtk.Button(label="Save")
            self.save_button.set_tooltip_text("Check the rules for mistakes and save this tab (Ctrl+S)")
            self.save_button.connect("clicked", lambda *_: self.on_save())
            self.edit_button = Gtk.Button(label="Open in my editor")
            self.edit_button.set_tooltip_text("Open this tab's file in your usual text editor")
            self.edit_button.connect("clicked", self.on_open_editor)
            close = Gtk.Button(label="Close")
            close.connect("clicked", lambda *_: self.close())
            bar.pack_start(self.save_button, False, False, 0)
            bar.pack_start(self.edit_button, False, False, 0)
            bar.pack_end(close, False, False, 0)
            if source:
                self.prefs_file = prefs_path(local)
                self.prefs = load_prefs(self.prefs_file)
                dark = self.prefs.get("dark_colours")
                if not isinstance(dark, bool):
                    dark = theme_is_dark()          # no choice made yet: follow the desktop theme
                self.dark_toggle = Gtk.CheckButton(label="Dark colours")
                self.dark_toggle.set_tooltip_text("Syntax colours for a dark background. Your choice is "
                                                  "remembered. It starts from your desktop theme.")
                self.dark_toggle.set_active(dark)
                self.dark_toggle.connect("toggled", self.on_dark_toggled)
                bar.pack_end(self.dark_toggle, False, False, 12)
                for page in self.pages.values():
                    page.apply_colours(dark)
            outer.pack_start(bar, False, False, 0)

            # the status line, and the full text of what git said when you want to read it
            self.status = Gtk.Label(xalign=0, wrap=True, selectable=True)
            self.status.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            outer.pack_start(self.status, False, False, 0)
            self.details_view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
            scroll = Gtk.ScrolledWindow()
            scroll.set_min_content_height(90)
            scroll.set_shadow_type(Gtk.ShadowType.IN)
            scroll.add(self.details_view)
            self.details = Gtk.Expander(label="Details")
            self.details.add(scroll)
            self.details.set_no_show_all(True)
            outer.pack_start(self.details, False, False, 0)

            accel = Gtk.AccelGroup()
            self.add_accel_group(accel)
            key, mod = Gtk.accelerator_parse("<Control>s")
            self.save_button.add_accelerator("clicked", accel, key, mod, Gtk.AccelFlags.VISIBLE)

            self.connect("delete-event", self.on_delete)
            self.connect("focus-in-event", self.on_focus)
            self.notebook.connect("switch-page", self.on_switch)
            self.show_all()
            self.details.hide()
            if tab == "shared" and self.shared:
                self.notebook.set_current_page(1)
            self.on_switch(self.notebook, None, self.notebook.get_current_page())
            if self.shared:
                self.run_task("Checking the shared rules...", ["status", "--json"], reload=False)
            else:
                self.set_status("ok", "Your local rules. Changes apply the next time you speak.")

        def on_dark_toggled(self, button):
            dark = button.get_active()
            for page in self.pages.values():
                page.apply_colours(dark)
            self.prefs["dark_colours"] = dark
            save_prefs(self.prefs_file, self.prefs)

        # --- status line ---
        def set_status(self, level, message, details=""):
            self.status.set_markup(status_markup(level, message))
            details = (details or "").strip()
            self.details_view.get_buffer().set_text(details)
            if details and level != "busy":
                self.details.show()
                self.details.set_expanded(level == "error")
            else:
                self.details.hide()

        def current_page(self):
            return self.local if self.notebook.get_current_page() == 0 or not self.shared else self.shared

        def on_switch(self, _nb, _page, index):
            page = self.local if index == 0 or not self.shared else self.shared
            self.save_button.set_sensitive(True)
            self.edit_button.set_sensitive(bool(page.path))

        # --- saving ---
        def on_save(self, page=None):
            """Check the rules, then save them. Returns True when saved."""
            page = page or self.current_page()
            if not page.path:
                self.set_status("error", "There is no file to save to.")
                return False
            text = page.text()
            result = check_syntax(ctl, text)
            if result["level"] != "ok":
                self.set_status("error", "Not saved. " + result["message"])
                self.jump_to_line(page, result.get("line", 0))
                return False
            try:
                write_file(page.path, text)
            except OSError as e:
                self.set_status("error", "Could not save %s: %s" % (page.path, e.strerror or e))
                return False
            page.saved()
            if page is self.shared:
                self.set_status("ok", "Saved. Push to send it to the repository; the service uses it the next time you speak.")
            else:
                self.set_status("ok", "Saved. The new rules apply the next time you speak.")
            return True

        def jump_to_line(self, page, line):
            if line and line > 0:
                it = page.buffer.get_iter_at_line(line - 1)
                page.buffer.place_cursor(it)
                page.view.grab_focus()
                # scroll once the text box has been laid out, or it has nowhere to scroll to
                GLib.idle_add(lambda: (page.view.scroll_to_iter(page.buffer.get_iter_at_line(line - 1),
                                                                0.1, True, 0.0, 0.3), False)[1])

        def on_open_editor(self, *_):
            page = self.current_page()
            if page.modified and not self.ask_save(page):
                return
            if page.path:
                subprocess.Popen(["xdg-open", page.path], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.set_status("ok", "Opened in your editor. Come back here and the changes are loaded.")

        def ask_save(self, page):
            """Offer to save a tab before something that would lose or ignore its edits."""
            dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                       text="Save your changes to the %s first?" % page.title.lower())
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
            dialog.add_button("Don't save", Gtk.ResponseType.REJECT)
            dialog.add_button("Save", Gtk.ResponseType.ACCEPT)
            answer = dialog.run()
            dialog.destroy()
            if answer == Gtk.ResponseType.ACCEPT:
                return self.on_save(page)
            return answer == Gtk.ResponseType.REJECT

        def on_delete(self, *_):
            for page in self.pages.values():
                if page.modified:
                    self.notebook.set_current_page(0 if page is self.local else 1)
                    if not self.ask_save(page):
                        return True          # stay open
            return False

        def on_focus(self, *_):
            """Another program (your editor) may have changed a file: show the new version."""
            if self.busy:
                return False
            for page in self.pages.values():
                if page.changed_on_disk() and not page.modified:
                    page.load()
                    self.set_status("ok", "%s was changed outside this window and has been reloaded." % page.title)
            return False

        # --- git actions (run in the background so the window stays alive) ---
        def set_busy(self, busy):
            self.busy = busy
            for b in getattr(self, "git_buttons", []):
                b.set_sensitive(not busy)
            self.save_button.set_sensitive(not busy)

        def run_task(self, text, args, reload=True, then=None, asked=False):
            if self.busy:
                return
            self.set_busy(True)
            self.set_status("busy", text)

            def work():
                result = run_ctl(ctl, "rules-sync", *args)
                GLib.idle_add(finish, result)

            def finish(result):
                self.set_busy(False)
                if result.get("blocked_folder") and not asked and self.ask_move_aside(result["blocked_folder"]):
                    # the old folder is out of the way: do what was asked in the first place
                    self.run_task("Moving the old folder aside...", ["move-aside", "--yes", "--json"],
                                  reload=False,
                                  then=lambda moved: moved["level"] == "ok" and
                                  self.run_task(text, args, reload, then, asked=True))
                    return False
                if reload and self.shared and not self.shared.modified:
                    self.shared.load()
                self.set_status(result["level"], result["message"], result.get("details", ""))
                if then:
                    then(result)
                return False

            threading.Thread(target=work, daemon=True).start()

        def ask_move_aside(self, folder):
            """The shared folder exists but is not a git copy. Offer to rename it. True = go ahead."""
            try:
                count = len(os.listdir(folder))
            except OSError:
                count = 0
            dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                       text="There is already a folder where the shared rules go")
            dialog.format_secondary_text(
                "%s\n\nIt holds %d item%s and is not a git copy, so the shared rules cannot use it.\n\n"
                "Move it aside? It is renamed (the name gets .old and the date added), nothing is deleted, "
                "and a fresh copy of your repository is made in its place."
                % (folder, count, "" if count == 1 else "s"))
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
            dialog.add_button("Move it aside", Gtk.ResponseType.ACCEPT)
            answer = dialog.run()
            dialog.destroy()
            return answer == Gtk.ResponseType.ACCEPT

        def on_pull(self, *_):
            if self.shared.modified:
                self.set_status("warn", "You have edits that are not saved. Save them first (they would be "
                                        "in the way of a Pull), then Push to merge them with the shared rules.")
                return
            self.run_task("Pulling...", ["pull", "--json"])

        def on_push(self, *_):
            if self.shared.modified and not self.on_save(self.shared):
                return                                 # a mistake in the file: say so, send nothing
            self.run_task("Pushing...", ["push", "--json"])

        def on_test(self, *_):
            self.run_task("Testing the connection...", ["test", "--json"], reload=False)

        def on_discard(self, *_):
            dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                                       text="Discard your changes to the shared rules?")
            dialog.format_secondary_text("Everything you changed since the last Push is thrown away and "
                                         "the version on the server is used instead.")
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
            dialog.add_button("Discard my changes", Gtk.ResponseType.ACCEPT)
            answer = dialog.run()
            dialog.destroy()
            if answer == Gtk.ResponseType.ACCEPT:
                self.shared.buffer.set_modified(False)
                self.run_task("Discarding...", ["reset", "--yes", "--json"])

    class App(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="org.nerdnatter.rules")
            self.win = None

        def do_activate(self):
            if self.win is None:
                self.win = RulesWindow(self)
                if on_ready:
                    on_ready(self.win)
            self.win.present()

    app = App()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
