# patch-cc

Interactive patcher for the Claude Code native binary. What it does and how to
use it: [README.md](README.md).

Before changing anything, read [docs/CONDUCT.md](docs/CONDUCT.md) — how we
build here: the mindset, the guardrails, and who commits (the user does). Then:

- [docs/PLAYBOOK.md](docs/PLAYBOOK.md) — runtime hook architecture, the patch
  reference, how to diagnose and repair a hook after a Claude update, and how
  to verify interactive PTY and routing flows.
- [docs/INTERNALS.md](docs/INTERNALS.md) — the Bun container format (both
  `BUNAOT01` AOT and pre-AOT JS+bytecode) and how the preload is embedded in
  place.

Verify with `uv run patch-cc doctor` (every patch against a clean bundle;
point it at the pristine copies in `~/.local/share/patch-cc/backups/` to sweep
older builds). There is no test suite by design — doctor against real bundles
is the check.

Be exact about what that covers: doctor validates every patch's config, parses
the generated preload (and each patch's plugin) with tree-sitter, then **bakes it
into a temp binary, verifies it byte-exact, and executes `--version`** — proving
every build writes, boots, and actually executes `/$bunfs/root/__patch_cc.js`
(the container layer included) — and asks the build's own `plugin validate`
whether its engine accepts each patch's plugin, failing any patch it refuses
(`apply` leaves those out the same way). It still never exercises endpoint discovery,
the saved key or the menu. Changes in `custom_models.py` or `menu.py` need
their real flows exercised, and preload/routing changes need a watched
interactive turn through a real or mock Anthropic-compatible endpoint; a green
sweep says nothing about those runtime flows. Nor does `--version` exercise a
patch's *feature* at runtime: it proves the preload loads and runs, not that a
streamed turn renders or a `ui.render` hook expands — behaviour changes still
want a real turn watched.
