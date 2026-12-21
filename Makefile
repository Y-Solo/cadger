# =============================================================================
# cadger — check, test, build.
#
# The controller, the CLI, the admin helper and the installer are Python (stdlib
# only, no package manager needed). The only "build" is the engine supervisor:
# tools/assemble.sh concatenates its POSIX sh parts into dist/supervise.sh.
# =============================================================================
SH_POSIX      := $(shell command -v dash 2>/dev/null || echo sh)
VERSION       := $(shell cat version)
DIST          := dist
PYTHON        := $(shell command -v python3 2>/dev/null || echo python)
SHELLCHECK    := $(shell command -v shellcheck 2>/dev/null)
SUPERVISOR_PARTS := $(shell sed -e 's/\#.*//' -e '/^[[:space:]]*$$/d' src/supervisor/MANIFEST)

.PHONY: help check lint test build install uninstall clean

help: ## show this help
	@printf 'cadger %s\n\n' "$(VERSION)"
	@printf 'make check     syntax-check the Python package and the POSIX supervisor\n'
	@printf 'make lint      shellcheck the supervisor parts and the shell loaders\n'
	@printf 'make test      run the Python test suite (controller, API, installer helpers, supervisor)\n'
	@printf 'make build     assemble the supervisor into dist/supervise.sh\n'
	@printf 'make install   sudo ./install.sh\n'
	@printf 'make uninstall sudo ./uninstall.sh\n'
	@printf 'make clean     remove dist/\n'

check: ## syntax-check everything
	$(PYTHON) -m compileall -q src/controller/ctrl src/controller/tests
	@$(PYTHON) -c "compile(open('tools/cadger-recovery', encoding='utf-8').read(), 'tools/cadger-recovery', 'exec')"
	@for f in $(SUPERVISOR_PARTS); do $(SH_POSIX) -n "$$f" || exit 1; done
	@for f in install.sh uninstall.sh tools/assemble.sh; do $(SH_POSIX) -n "$$f" || exit 1; done
	@echo "check: ok"

lint: ## shellcheck the shell parts
	@test -n "$(SHELLCHECK)" || { echo "shellcheck is not installed" >&2; exit 1; }
	$(SHELLCHECK) -s sh $(SUPERVISOR_PARTS)
	$(SHELLCHECK) -s sh install.sh uninstall.sh tools/assemble.sh

test: ## run the whole test suite
	cd src/controller && PYTHONPATH=. $(PYTHON) -m unittest discover -s tests -t .

build: ## assemble the engine supervisor
	sh tools/assemble.sh --manifest src/supervisor/MANIFEST --base . \
		--out $(DIST)/supervise.sh --syntax sh --shebang '#!/bin/sh'

install: ## install cadger (root)
	sudo ./install.sh

uninstall: ## remove cadger (root)
	sudo ./uninstall.sh

clean:
	rm -rf $(DIST) src/controller/ctrl/__pycache__ src/controller/tests/__pycache__
