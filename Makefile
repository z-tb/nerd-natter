# Nerd Natter dictation. Everything here is a thin wrapper around ./nn-ctl, which the
# Cinnamon applet uses too. Settings live in ~/.config/nerd-natter/config.env.
# Give a value here to override it for one run:  make run MODEL_DIR=/other/model
#
#   make build       build the Docker image (or the Python environment, in venv mode)
#   make install     add the panel applet, icons and menu entry
#   make run         start dictation (the service and the key watcher)
#   make stop        stop dictation
#   make uninstall   remove the applet, icons, menu entry and autostart entry
#   make test        run the tests (no Docker, microphone or desktop needed)
#   make patch       check that the patches fit your nerd-dictation (it is never changed)
#   make push        git push
#   make tag         tag and release the version in the VERSION file (uses the gh tool)
#
# First time? ./install.sh asks questions and sets everything up for you.

CTL = $(CURDIR)/nn-ctl

.DEFAULT_GOAL := help
.PHONY: help build install run stop uninstall status logs test patch push tag

help:
	@sed -n 's/^#   make /  make /p' $(firstword $(MAKEFILE_LIST))

build:
	@$(CTL) sync-version >/dev/null
	@if [ "$$($(CTL) get RUN_MODE)" = venv ]; then $(CTL) setup-venv; else $(CTL) build; fi

install:
	@$(CTL) install-applet
	@echo "Installed. Add the applet: right-click the panel > Applets > Nerd Natter."
	@echo "Not listed? Reload Cinnamon (Alt+F2, r, Enter)."

run:
	@$(CTL) start

stop:
	@$(CTL) stop

uninstall:
	@$(CTL) uninstall-applet
	@echo "Removed. Your settings (~/.config/nerd-natter) and models were left alone."

status:
	@$(CTL) status

logs:
	@$(CTL) logs

test:
	@python3 -m unittest discover -s tests -v

patch:
	@$(CTL) patch

push:
	git push

# Makes a GitHub release, and the tag with it, named after the VERSION file (0.7.2 gives v0.7.2).
# Push first: the tag goes on what GitHub has, and the tag is never moved once it exists.
tag:
	@v=v$$(cat VERSION); \
	if git rev-parse -q --verify "refs/tags/$$v" >/dev/null || git ls-remote --exit-code --tags origin "refs/tags/$$v" >/dev/null 2>&1; then \
		echo "$$v already exists. Change the VERSION file for a new release."; exit 1; fi; \
	if [ -n "$$(git status --porcelain)" ]; then echo "You have changes that are not committed yet."; exit 1; fi; \
	if [ -n "$$(git log '@{u}..HEAD' 2>/dev/null)" ]; then echo "Some commits are not pushed yet. Run: make push"; exit 1; fi; \
	gh release create "$$v" --generate-notes --title "Nerd Natter $$v"

# vim: set noexpandtab tabstop=8 shiftwidth=8:
