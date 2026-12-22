# patch-cc

[![CI](https://github.com/anfreire/patch-cc/actions/workflows/ci.yml/badge.svg)](https://github.com/anfreire/patch-cc/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/patch-cc)](https://pypi.org/project/patch-cc/)

An interactive patcher for the **Claude Code native binary** — including Bun
AOT-compiled builds (`2.1.339+`) as well as earlier JS+bytecode builds. Pick
the tweaks you want — live thinking streaming, expanded tool calls and thinking
blocks, coloured diffs for new files, subagent prompts and model overrides,
persistent max effort, your own startup name, **custom models through your own
Anthropic-compatible endpoint** — and apply them to your installed `claude`.
Fully reversible: a pristine backup is kept, `patch-cc restore` puts it back.
No Node, no Bun.

```bash
uvx --no-cache patch-cc        # fullscreen menu, no install needed
```

![patch-cc interactive patcher](https://raw.githubusercontent.com/anfreire/patch-cc/main/docs/demo.gif)

## Requirements

- **Linux or macOS**
- **Python 3.11+**
- **[uv](https://docs.astral.sh/uv/)** — how patch-cc is run and installed
  below. Install it with `curl -LsSf https://astral.sh/uv/install.sh | sh`.
  Not using uv? `pipx install patch-cc` (or `pip install patch-cc`) works too;
  it is an ordinary PyPI package.
- **macOS only:** the Xcode command line tools, for `codesign` — a patched
  binary has to be re-signed or macOS refuses to run it.

The menu is a single centered panel: move with `↑ ↓`, toggle with `space`,
press `s` to apply. Patches that carry a setting — subagent models, custom
models, the startup name, the `--version` marker — open a centered modal on
`enter`, and the row then shows what you chose. Built-in Claude model names
and subagents are **discovered from your binary itself** (and custom models
from your endpoint, with manual entry available), so a custom model id or alias
can never silently shadow a Claude model. Typing exists only for the genuinely
free-text values.

The menu remembers your selection, including the settings of patches you
switch off, and its header says when the binary differs from it.

Prefer it always available on your PATH? Install it:

```bash
uv tool install patch-cc
patch-cc                       # then just run it
```

## What it can do

| Group | Patch | |
|---|---|---|
| Output & display | Detailed tool calls | Expand collapsed read/search tool calls inline — no `ctrl+o` |
| | Colour new files as diffs | Show newly created files through Claude's native green `+` diff renderer |
| | Fix blank thinking blocks | Opt out of the server-side experiment that can empty every thinking block |
| | Always show thinking | Expand finished thinking blocks inline without needing `ctrl+o` |
| | Stream thinking live | Stream reasoning live above the spinner as the server sends it, without mutating SSE frames or transcripts (some models send each thought only once it is finished) |
| | Show subagent prompts | Show the `Prompt:` sent to subagents outside `ctrl+o` |
| Models & effort | Persist max effort | Remember `max` effort across new sessions while keeping in-session `/effort` switches working |
| | Custom models | Register external models and route them to an Anthropic-compatible endpoint — see [Custom models](#custom-models) |
| | Override subagent models | Pin built-in subagents (`Explore`, `Plan`, …) to any discovered or custom model |
| Chrome & branding | Disable spinner tips | Turn spinner tips off unless your own `spinnerTipsEnabled` says otherwise |
| | Mark `--version` as patched | Appends `(patched)` — or any marker you choose |
| | Custom startup name | Defaults to `<your username>'s Code` |

## Usage

The menu is the one place choices are made; two commands act on them (shown
with `uvx --no-cache`; drop it if you installed the tool):

```bash
uvx --no-cache patch-cc apply     # bake the saved selection — after a Claude update, this is all you need
uvx --no-cache patch-cc restore   # put the original back
```

`apply` takes no flags: it bakes exactly what the menu would open on — your
saved selection, else what the installed binary already records, else the
default set — and validates custom model ids and aliases against Claude's own
built-in names on the installed binary. The saved selection is a readable file
(`~/.cache/patch-cc/selection.json`, under `$XDG_CACHE_HOME` when set) if you
ever want to script it.

## Custom models

Register models served by your own **Anthropic Messages endpoint** beside
Claude's — in `/model`, `--model`, and the status line. The endpoint can be a
proxy (CLIProxyAPI, OmniRoute, 9router, LiteLLM, …), a provider's
Anthropic-compatible API, or a local server such as Ollama; patch-cc runs no
server and vouches for none of them. If you have no preference,
[EasyCLIProxyAPI](https://github.com/router-for-me/EasyCLIProxyAPI) is the one
patch-cc is tested against. Only the chosen models' requests are diverted.
Claude models keep their endpoint, your login and every feature, and your
`~/.claude/settings.json` on disk is never modified with injected models.

In the menu, open **Custom models** (`?` there opens this section) and set
the **Endpoint**: the base URL before `/v1/messages`, such as
`http://127.0.0.1:8317` or `https://api.z.ai/api/anthropic`. Add a **Key** if
the endpoint needs one, then open **Models**: `tab` lists what the endpoint
offers, `space` picks, `a` adds an id by hand, and `enter` edits a model's
name, `/model` alias, context window and effort levels. Names, windows and
levels come from the endpoint where it reports them; a model with a default
and a larger window offers both, and the window and effort pickers take your
own value under `c` (`256k`, `272000`, `1m`; a comma-separated ladder). Without
a window, Claude's own default for a model it does not know stands (1M on
`2.1.339`), and nothing checks a number you type.
Discovery only suggests: `apply` never contacts the endpoint and bakes exactly
what was chosen, so it replays unchanged after a Claude update.

**The key.** The patched binary sends `PATCH_CC_API_KEY` when it is set, and
otherwise the key the menu saves to `~/.local/share/patch-cc/api-key` (mode 600,
under `$XDG_DATA_HOME` when set). It goes out as both `Authorization: Bearer`
and `x-api-key`, read per request, so a new key needs no re-apply. Your Claude
login is removed from those requests. No key means no credential header, which
is what keyless local servers expect. The key never enters the binary or the
saved selection.

**What the endpoint must speak** is Anthropic's
[gateway protocol](https://code.claude.com/docs/en/llm-gateway-protocol). Routed
turns always carry the full history and never mid-conversation system messages
or context edits; token counting may 404. Three things endpoints get wrong:

- The final `message_delta.usage` must be the whole object, with cache tokens
  subtracted and `input_tokens` at least 1.
- `stop_reason: "refusal"` makes Claude Code re-run the turn on a Claude
  fallback model at Anthropic, carrying the routed conversation.
- CLIProxyAPI and LiteLLM listen on all interfaces by default. Bind them to
  `127.0.0.1` (`server.host`, `--host`).

HTTP is accepted on loopback only; remote endpoints need HTTPS. Effort is a
request setting the endpoint translates; the menu offers the ladder cut at
each top Claude can express, or **off**. A model that reports no levels starts
off — nothing is offered that was not declared, since Claude Code would
otherwise offer every level to a model it does not know. Levels a model
excludes are switched off through `CLAUDE_CODE_MODEL_CAPABILITIES` (your own
entries in that variable win), and the `/effort` and `/model` pickers stop at
the declared top through Claude's per-model `maxEffortLevel` setting (a lower
cap in your own settings still wins). Managed `availableModels` allowlists
still apply. Bedrock, Vertex and Foundry modes are out of scope.

## After a Claude update

Claude auto-updates roughly daily and replaces the binary, which reverts the
patch. Run `patch-cc apply` — it bakes your saved selection into the new build
— or open `patch-cc`, whose header reads **pending apply** until you do. The
startup name and the `--version` marker are visible tells too.

## How it works

Claude Code ships as a Bun single-file executable; starting with `2.1.339`,
Claude compiles its JavaScript ahead-of-time into native code (`BUNAOT01`), so
there is no embedded JavaScript source left to rewrite.

Instead of mutating Claude's minified code or unlinking precompiled bytecode,
patch-cc embeds a single, self-contained preload module
(`/$bunfs/root/__patch_cc.js`) into the binary's `.bun` section and appends
`--preload` to Bun's `compileExecArgv`. Every pristine byte stays exactly
where it was — zero AOT code or bytecode invalidated, only a few kilobytes
added to the binary — and the same mechanism works uniformly on both Bun AOT
builds (`2.1.339+`) and legacy JS+bytecode builds. UI, tip, streaming, and
subagent hooks run through small official Claude Code plugins, one per patch,
materialized under `~/.local/share/patch-cc/plugins/` (leaving `~/.claude/`
untouched) — so a hook a given Claude build refuses costs that one patch, not
the rest: `apply` asks the build first, leaves that patch out and says so. Before replacing your installed binary, `patch-cc` validates the
container byte-exact and boot-tests `<staged> --version` to prove the preload
actually loads and executes.

See [docs/INTERNALS.md](docs/INTERNALS.md) for the container format and AOT
embedding, and [docs/PLAYBOOK.md](docs/PLAYBOOK.md) for the runtime hook
surfaces and maintenance workflow. Changing anything here starts at
[docs/CONDUCT.md](docs/CONDUCT.md) — how this is built, and what a patch has to
prove before it ships.

## Credits

Originally inspired by
[a-connoisseur/patch-claude-code](https://github.com/a-connoisseur/patch-claude-code)
and [clodex](https://github.com/gxjansen/clodex), now redesigned around Bun's
native embedded preload and Claude Code's official `ui.render` plugin surface.

## License

MIT

---

**More agent tooling** — [summon-cc](https://github.com/anfreire/summon-cc): give your agent a crew of Claude Code workers · [cc-oc](https://github.com/anfreire/cc-oc): drive opencode from inside Claude Code · [omoctl](https://github.com/anfreire/omoctl): manage oh-my-openagent profiles · [wiki-spaces](https://github.com/anfreire/wiki-spaces): a wiki your AI agent keeps
