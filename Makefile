# =============================================================================
# cadger — build, test and install.
#
# Everything here works without network access and without a package manager:
# the "build" is nothing but concatenating the source parts into one script
# (see tools/assemble.sh), so `make` is a convenience, never a requirement.
# =============================================================================
SH            := /bin/bash
# The POSIX scripts (the supervisor) are checked with a real POSIX shell when one is
# present: on Fedora and Bluefin '/bin/sh' IS bash, so bare 'sh -n' would validate the
# supervisor as bash and let a bashism ship undetected.
SH_POSIX      := $(shell command -v dash 2>/dev/null || echo sh)
VERSION       := $(shell cat version)
DIST          := dist
ASSEMBLE      := sh tools/assemble.sh --base .
SHELLCHECK    := $(shell command -v shellcheck 2>/dev/null)

.PHONY: help build check lint test test-unit test-integration install uninstall dist clean

help: ## show this help
	@printf 'cadger %s\n\n' "$(VERSION)"
	@grep -hE '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk -F':.*?## ' '{printf "  make %-16s %s\n", $$1, $$2}'

build: ## assemble the single-file scripts into dist/
	@$(ASSEMBLE) --manifest src/cli/MANIFEST --out $(DIST)/cadger --syntax bash \
		--shebang '#!/usr/bin/env bash' --define @VERSION@=$(VERSION)
	@$(ASSEMBLE) --manifest src/admin/MANIFEST --out $(DIST)/cadger-admin --syntax bash \
		--shebang '#!/usr/bin/env bash' --define @VERSION@=$(VERSION)
	@$(ASSEMBLE) --manifest src/supervisor/MANIFEST --out $(DIST)/supervise.sh --syntax sh \
		--shebang '#!/bin/sh'

check: ## syntax-check every shell part (no shellcheck needed)
	@fail=0; \
	for f in install.sh uninstall.sh $$(find src tools tests -name '*.sh' -o -name 'cadger' -o -name '*.bash' | sort); do \
		case "$$f" in src/supervisor/*) $(SH_POSIX) -n "$$f" || fail=1 ;; *) bash -n "$$f" || fail=1 ;; esac; \
	done; \
	[ "$$fail" = 0 ] && echo "syntax: OK ($$(expr 2 + $$(find src tools tests -name '*.sh' | wc -l)) files)" || exit 1

lint: ## run shellcheck when it is installed
	@if [ -z "$(SHELLCHECK)" ]; then echo "shellcheck not installed — skipped (make check still runs bash -n)"; exit 0; fi
	@# One pass over the SOURCE parts (the assembled artifact is generated code).
	$(SHELLCHECK) -x -S warning install.sh uninstall.sh $$(find src tools tests -name '*.sh')

test: test-unit test-integration test-controller ## run the whole test suite

test-unit: build ## unit tests (pure, no root, no podman)
	@sh tests/run.sh unit

test-integration: build ## integration tests in a sandbox tree (no root, no podman)
	@sh tests/run.sh integration

test-controller: ## unit tests of the controller package (stdlib unittest)
	@python3 -m unittest discover -s src/controller/tests -t src/controller

test-one: build ## one test file while iterating: make test-one F=tests/unit/test_flags.sh
	@test -n "$(F)" || { echo "usage: make test-one F=tests/unit/test_x.sh"; exit 2; }
	@test -f "$(F)" || { echo "no such test file: $(F)"; exit 2; }
	@bash "$(F)"

test-one-py: ## one controller test by name: make test-one-py T=test_proxy
	@test -n "$(T)" || { echo "usage: make test-one-py T=test_proxy"; exit 2; }
	@python3 -m unittest discover -s src/controller/tests -t src/controller -k "$(T)" -v

install: ## install on this machine (needs root: sudo make install)
	@sudo ./install.sh

uninstall: ## remove everything cadger installed (needs root)
	@sudo ./uninstall.sh

dist: build ## release tarball + checksums in dist/
	@git archive --format=tar.gz --prefix=cadger/ -o $(DIST)/cadger.tar.gz HEAD 2>/dev/null || \
		tar czf $(DIST)/cadger.tar.gz --transform 's,^,cadger/,' \
			--exclude-vcs --exclude=$(DIST) --exclude=.git .
	@cp $(DIST)/cadger.tar.gz $(DIST)/cadger-$(VERSION).tar.gz
	@( cd $(DIST) && sha256sum cadger.tar.gz cadger-$(VERSION).tar.gz > SHA256SUMS )
	@ls -l $(DIST)

clean: ## remove build output
	@rm -rf $(DIST)
