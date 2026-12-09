# CONDUCT.md — patch-cc

How we build here. What the project *is* and how to use it live in the
[README](../README.md); this file is the *how*, not the *what*. Read it before
touching the preload runtime or the container layer.

## Mindset

Every change reaches for the **minimal, elegant, graceful** form — the simplest
shape that already absorbs every case, found rather than bolted on.

- **Grace, not branches.** Dissolve edge cases into the common path instead of
  guarding them with an `if`. Empty, missing, already-applied, absent-on-this-
  build should flow through the *same* code as the normal case. A special-case
  branch you could dissolve is a miss, not a smaller win.
- **DRY — one source of truth.** Every value, rule, and fact has one home;
  everything else links to it. This holds for the docs too: if it's in the
  README, don't restate it here. Two copies drift, and the reader can't tell
  which one is true.
- **Cut, don't accrete.** Keep the smallest surface that does the job. Delete
  superseded code, flags, and comments in the same change; add no abstraction
  for a caller that doesn't exist yet.

## Guidelines

- **Never corrupt the user's binary.** Writes are staged, re-extracted, and
  verified byte-exact before replacing the original, and a pristine backup
  always exists for `restore`. A bug should leave a working `claude`, never a
  brick.

- **Never pollute `~/.claude/`.** Runtime overlays (`settings.json` custom
  models, aliases, effort caps, default thinking summaries, spinner tips) stay
  in memory — sync-read virtual FDs, stripped again from any save before it
  lands, never persisted onto the user's config file. Any files patch-cc owns
  (backups, API key, the patch plugins) live exclusively under
  `$XDG_DATA_HOME/patch-cc` (or `~/.local/share/patch-cc`) and
  `$XDG_CACHE_HOME/patch-cc`.

- **One input, and the menu is its editor.** `apply` bakes the saved selection
  — the file the menu writes — and nothing else: no flag, no environment, no
  guess. The menu and `apply` read it through the same `cache.seed`, so what
  the menu shows is what `apply` bakes, and a successful bake writes it back,
  so the file always describes the last one. What a build cannot honour is
  said and skipped, never silent; a file that will not parse is refused by
  `apply` (which acts) and shown over the binary's own state by the menu
  (which only shows). Nothing contacts an endpoint to bake: discovery only
  suggests ids in the menu. A key never enters the binary, the manifest or the
  selection.

- **Ride official and protocol surfaces, not minified internals.** Claude Code
  compiles its bundle to native AOT code (`BUNAOT01`), so minified JS internals
  are not a durable patching surface. Prefer official surfaces in order:
  1. Claude's own plugin hooks (`ui.render`) and config/env contracts
     (`settings.json`, `CLAUDE_CODE_MODEL_CAPABILITIES`,
     `CLAUDE_CODE_MAX_CONTEXT_TOKENS`).
  2. Wire protocol boundaries (`globalThis.fetch` on `/v1/messages` and
     `/v1/messages/count_tokens`, Anthropic SSE frames).
  3. Minimal, narrowly scoped stdio/console boundaries (`branding`,
     `version-marker`).

  When a feature cannot be done gracefully on those surfaces without brittle
  hacks or UX regressions, drop it rather than shipping a clumsy approximation.

- **One cohesive preload, zero dead code.** All selected patches compose into a
  single `/$bunfs/root/__patch_cc.js` module with one `fetch` hook, one
  `settings.json` overlay, and one `JSON.parse` hook — never stacked wrappers,
  and never emitting hooks for unselected patches. Every generated JS artifact
  passes the tree-sitter syntax gate before touching disk.

- **Never move a byte you did not write.** Bun reads payloads through offsets
  into the `.bun` arena and (from `2.1.339`) maps AOT machine code and rodata
  at pinned virtual addresses. Appending our preload module after the arena and
  growing only the tail segment leaves every pristine byte, AOT section,
  bytecode record, and unknown Bun tail record untouched in place
  ([INTERNALS.md](INTERNALS.md#the-rule-never-move-a-pristine-byte)).

- **Verify what `doctor` does — and what it does not.** `doctor` proves config
  validation, JS syntax, container write + byte-exact verification, and that
  Bun boots the baked binary and executes the embedded preload (`--version`).
  It does **not** prove interactive PTY rendering, SSE streaming, `ui.render`
  expansion, or custom-model routing. Behaviour changes always want a watched
  live turn in an isolated environment ([PLAYBOOK.md](PLAYBOOK.md)).

- **The user controls commits and releases.** Don't commit, push, or publish
  unless asked.

The binary format and AOT preload embedding: [INTERNALS.md](INTERNALS.md).
The runtime hook surfaces and verification workflow: [PLAYBOOK.md](PLAYBOOK.md).
