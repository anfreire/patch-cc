"""Unified ``/$bunfs/root/__patch_cc.js`` preload and plugin generator.

All twelve visible patches (plus hidden ``peer-envelope``) compile into one
minimal, self-contained preload module that Bun loads before Claude Code starts,
paired with one minimal official Claude Code plugin per hook-backed patch (for
``ui.render``, ``turn.step``, ``command.run`` and ``agent.spawn``)
materialized under ``$XDG_DATA_HOME/patch-cc/plugins/<patch-id>/``. The engine
refuses a hooks module whole and allows one per plugin, so a plugin per patch is
what keeps an event one build lacks from costing every other patch. Every
emitted JS payload is pure ASCII and parsed from scratch through
:mod:`patch_cc.syntax` before it can reach a binary.
"""

from __future__ import annotations

import json

from .. import syntax
from ..bun.container import BOOT_CHECK_ENV, BOOT_CHECK_SENTINEL
from ..custom_models import EFFORT_LADDER, KEY_ENV, CustomModel, aliases
from .base import RuntimeConfig, js_string

HOOKS_JSON = '{"modules":["./hooks.js"]}\n'
HOOKS_MODULE = "hooks/hooks.js"
STATE_CONTRACT = "types/index.d.ts"
_PLUGIN_STATE = {"live-thinking": "{ frame: number }"}
HEADLESS_PLUGINS = frozenset({"subagent-models"})
SYNCED_WINDOW_ENV = "PATCH_CC_SYNCED_CONTEXT_TOKENS"


def _plugin_name(patch_id: str) -> str:
    return f"patch-cc-{patch_id}"


def _plugin_json(patch_id: str) -> str:
    manifest = {
        "name": _plugin_name(patch_id),
        "version": "1.0.0",
        "description": f"patch-cc runtime hooks for {patch_id}",
        "author": {"name": "patch-cc"},
    }
    if patch_id in _PLUGIN_STATE:
        manifest["types"] = "./" + STATE_CONTRACT
    return json.dumps(manifest, separators=(",", ":")) + "\n"


def _state_contract(patch_id: str) -> str:
    return (
        "declare module 'claude-code' {\n"
        "  interface PluginState {\n"
        f"    '{_plugin_name(patch_id)}': {_PLUGIN_STATE[patch_id]}\n"
        "  }\n"
        "}\n"
    )


def _format_window(tokens: int) -> str:
    if tokens >= 1_000_000 and tokens % 1_000_000 == 0:
        return f"{tokens // 1_000_000}M"
    if tokens >= 1_000 and tokens % 1_000 == 0:
        return f"{tokens // 1_000}k"
    return f"{tokens:,}"


def _describe_model(model: CustomModel) -> str:
    parts = ["Custom via patch-cc"]
    if model.context > 0:
        parts.append(f"{_format_window(model.context)} context")
    if model.alias:
        parts.append(f"/model {model.alias}")
    return " · ".join(parts)


def _capability_spec(model: CustomModel) -> str:
    """``CLAUDE_CODE_MODEL_CAPABILITIES`` fragment for one custom model."""
    caps = ["-mid_conv_system", "-mid_conv_tool_change", "-context_management"]
    if not model.efforts:
        caps.extend(["-effort", "-xhigh_effort", "-max_effort"])
    else:
        caps.append("effort")
        caps.append("xhigh_effort" if "xhigh" in model.efforts else "-xhigh_effort")
        caps.append("max_effort" if "max" in model.efforts else "-max_effort")
    return f"{model.id}={','.join(caps)}"


def _max_effort_for(model: CustomModel) -> str | None:
    """Highest supported rung on Claude's ladder, or ``None`` when effort is off."""
    rungs = [level for level in EFFORT_LADDER if level in model.efforts]
    return rungs[-1] if rungs else None


MAX_EFFORT_STATE = "max-effort.json"

_STATE_FILE_JS = (
    '$.plugin.root.replace(/[\\\\/]+$/, "").replace(/[^\\\\/]+[\\\\/]+[^\\\\/]+$/, "")'
    f' + "{MAX_EFFORT_STATE}"'
)

_MAX_EFFORT_HOOKS = (
    "  let effortUnconfirmed = false;\n"
    '  on("command.run", { command: "effort" }, async ($, e, next) => {\n'
    "    const r = await next(e);\n"
    "    effortUnconfirmed = true;\n"
    "    const level = e.args.trim().toLowerCase();\n"
    '    if (!["low", "medium", "high", "xhigh", "max", "auto"].includes(level)) return r;\n'
    f"    const file = {_STATE_FILE_JS};\n"
    "    try {\n"
    '      await $.fs.write(file, JSON.stringify({ active: level === "max" }) + "\\n");\n'
    '      if (level === "max") $.ui.toast("max effort saved for new sessions");\n'
    "    } catch {}\n"
    "    return r;\n"
    "  }).catch(($, e, next) => next(e));\n"
    '  on("command.run", { command: "model" }, async ($, e, next) => {\n'
    "    const r = await next(e);\n"
    "    effortUnconfirmed = true;\n"
    "    return r;\n"
    "  }).catch(($, e, next) => next(e));\n"
    '  on("turn.step", async function* ($, e, next) {\n'
    "    if (effortUnconfirmed && e.agentId === undefined) {\n"
    "      effortUnconfirmed = false;\n"
    f"      const file = {_STATE_FILE_JS};\n"
    "      try {\n"
    '        await $.fs.write(file, JSON.stringify({ active: e.effort === "max" }) + "\\n");\n'
    "      } catch {}\n"
    "    }\n"
    "    yield* next(e);\n"
    "  });\n"
)


def plugin_files(config: RuntimeConfig) -> dict[str, dict[str, str]]:
    """Each plugin's files by path under its own root, keyed by the patch it serves."""
    return {
        patch_id: {
            ".claude-plugin/plugin.json": _plugin_json(patch_id),
            "hooks/hooks.json": HOOKS_JSON,
            HOOKS_MODULE: "export function register(on) {\n" + hooks + "}\n",
            **(
                {STATE_CONTRACT: _state_contract(patch_id)}
                if patch_id in _PLUGIN_STATE
                else {}
            ),
        }
        for patch_id, hooks in _plugin_hooks(config).items()
    }


def _plugin_hooks(config: RuntimeConfig) -> dict[str, str]:
    """Hook registrations per patch: one plugin each, so a refused event costs one patch."""
    hooks: dict[str, str] = {}

    if config.tool_calls:
        hooks["tool-calls"] = (
            '  on("ui.render", { component: "ToolGroup" }, ($, e, next) =>\n'
            "    Array.isArray(e.props.calls) && e.props.calls.length > 0\n"
            "      ? next({ ...e, props: { ...e.props, isExpanded: true } })\n"
            "      : next(e)\n"
            "  );\n"
        )
    if config.thinking_inline:
        hooks["thinking-inline"] = (
            '  on("ui.render", { component: "ToolGroup" }, ($, e, next) =>\n'
            "    !Array.isArray(e.props.calls) || e.props.calls.length === 0\n"
            "      ? next({ ...e, props: { ...e.props, isExpanded: true } })\n"
            "      : next(e)\n"
            "  );\n"
        )

    if config.create_diff:
        hooks["create-diff"] = (
            '  on("ui.render", { component: "ToolResult" }, ($, e, next) => {\n'
            '    if (e.props.tool !== "Write" || e.props.isErrored) return next(e);\n'
            "    const out = e.props.output;\n"
            '    if (!out || typeof out !== "object" || out.type !== "create" || typeof out.content !== "string" || !out.content) {\n'
            "      return next(e);\n"
            "    }\n"
            '    const body = out.content.endsWith("\\n") ? out.content.slice(0, -1) : out.content;\n'
            '    const lines = body.split("\\n");\n'
            "    if (lines.length === 0) return next(e);\n"
            "    return next({\n"
            "      ...e,\n"
            "      props: {\n"
            "        ...e.props,\n"
            "        output: {\n"
            "          ...out,\n"
            '          type: "update",\n'
            '          originalFile: "",\n'
            "          structuredPatch: [{\n"
            "            oldStart: 1,\n"
            "            oldLines: 0,\n"
            "            newStart: 1,\n"
            "            newLines: lines.length,\n"
            '            lines: lines.map((l) => "+" + l),\n'
            "          }],\n"
            "        },\n"
            "      },\n"
            "    });\n"
            "  });\n"
        )

    if config.subagent_prompt:
        hooks["subagent-prompt"] = (
            '  on("ui.render", { component: "ToolUse" }, async ($, e, next) => {\n'
            '    if (e.props.tool !== "Agent" || e.props.isExpanded) return next(e);\n'
            '    const prompt = e.props.input && typeof e.props.input.prompt === "string" ? e.props.input.prompt : "";\n'
            "    const row = await next(e);\n"
            "    if (!prompt || !row) return row;\n"
            "    const ui = await $.ui.resolve(e);\n"
            '    const allLines = prompt.split("\\n");\n'
            "    const shown = allLines.length > 7\n"
            '      ? allLines.slice(0, 7).join("\\n") + `\\n\\u2026 (+${allLines.length - 7} lines)`\n'
            "      : prompt;\n"
            "    return ui.Box({\n"
            '      flexDirection: "column",\n'
            "      children: [\n"
            "        row,\n"
            "        ui.Box({\n"
            '          flexDirection: "column",\n'
            "          paddingLeft: 2,\n"
            "          children: [\n"
            '            ui.Text({ color: "success", weight: "bold", children: "Prompt:" }),\n'
            "            ui.Box({ paddingLeft: 2, children: [ui.Markdown({ text: shown })] }),\n"
            "          ],\n"
            "        }),\n"
            "      ],\n"
            "    });\n"
            "  });\n"
        )

    if config.max_effort:
        hooks["max-effort"] = _MAX_EFFORT_HOOKS

    if config.live_thinking:
        hooks["live-thinking"] = (
            f'  const frameRef = {{ plugin: "{_plugin_name("live-thinking")}", key: "frame" }};\n'
            '  let liveThinking = "";\n'
            "  let liveBlock = -1;\n"
            "  let thinkingActive = false;\n"
            "  let frame = 0;\n"
            '  let rowId = "";\n'
            "  let inTranscript = false;\n"
            "  const preview = (ui, text) => ui.Box({\n"
            '    flexDirection: "row",\n'
            "    marginTop: 1,\n"
            "    children: [\n"
            '      ui.Text({ dimColor: true, children: "\\u2234 " }),\n'
            "      ui.Box({\n"
            '        flexDirection: "column",\n'
            "        flexGrow: 1,\n"
            "        children: [ui.Markdown({ text, dimColor: true })],\n"
            "      }),\n"
            "    ],\n"
            "  });\n"
            '  on("turn.step", async function* ($, e, next) {\n'
            "    const isMain = e.agentId === undefined;\n"
            "    const redraw = async () => {\n"
            "      try {\n"
            "        await $.state.set(frameRef, ++frame);\n"
            "      } catch {\n"
            '        try { $.ui.invalidate("ui.render"); } catch {}\n'
            "      }\n"
            "    };\n"
            "    try {\n"
            "      for await (const chunk of next(e)) {\n"
            '        if (isMain && (thinkingActive || chunk.kind === "thinking")) {\n'
            '          thinkingActive = chunk.kind === "thinking";\n'
            "          if (thinkingActive) {\n"
            "            if (chunk.index !== liveBlock) {\n"
            '              liveThinking = "";\n'
            '              rowId = "thought-" + frame;\n'
            "              try {\n"
            "                inTranscript = (await $.ui.place({ id: rowId })).isPlaced;\n"
            "              } catch {\n"
            "                inTranscript = false;\n"
            "              }\n"
            "            }\n"
            "            liveBlock = chunk.index;\n"
            "            liveThinking += chunk.text;\n"
            "          }\n"
            "          redraw();\n"
            "        }\n"
            "        yield chunk;\n"
            "      }\n"
            "    } finally {\n"
            "      if (isMain) {\n"
            "        liveBlock = -1;\n"
            "        if (thinkingActive) {\n"
            "          thinkingActive = false;\n"
            "          redraw();\n"
            "        }\n"
            "      }\n"
            "    }\n"
            "  });\n"
            '  on("ui.render", { component: "Placed" }, async ($, e, next) => {\n'
            f'    if (e.props.plugin !== "{_plugin_name("live-thinking")}" || e.props.id !== rowId) return next(e);\n'
            "    try { await $.state.get(frameRef); } catch {}\n"
            '    const text = thinkingActive ? liveThinking.trim() : "";\n'
            "    if (!text) return next(e);\n"
            "    return preview(await $.ui.resolve(e), text);\n"
            "  });\n"
            '  on("ui.render", { component: "Spinner" }, async ($, e, next) => {\n'
            "    try { await $.state.get(frameRef); } catch {}\n"
            "    const row = await next(e);\n"
            '    const text = thinkingActive && !inTranscript ? liveThinking.trim() : "";\n'
            "    if (!text) return row;\n"
            "    const ui = await $.ui.resolve(e);\n"
            "    const thought = preview(ui, text);\n"
            "    return row\n"
            '      ? ui.Box({ flexDirection: "column", children: [thought, row] })\n'
            "      : thought;\n"
            "  });\n"
        )

    if config.subagent_models:
        alias_map = {k.lower(): v for k, v in aliases(config.custom_models).items()}
        resolved_pins = {
            agent: alias_map.get(target.lower(), target)
            for agent, target in sorted(config.subagent_models.items())
        }
        pins_json = json.dumps(resolved_pins, separators=(",", ":"))
        hooks["subagent-models"] = (
            f"  const _agentPins = {pins_json};\n"
            '  on("agent.spawn", ($, e, next) => {\n'
            '    if (e.fork || e.resume || e.model || !e.provider || e.provider.tier !== "core") {\n'
            "      return next(e);\n"
            "    }\n"
            "    const pin = _agentPins[e.subagentType];\n"
            "    if (!pin) return next(e);\n"
            "    return next({ ...e, model: pin });\n"
            "  }).catch(($, e, next) => next(e));\n"
        )

    return hooks


def _settings_block(config: RuntimeConfig) -> str:
    """Virtual-FD ``settings.json`` overlay: sync reads see it, a save is stripped of it."""
    picker_rows = [
        {
            "model": m.id,
            "label": m.label,
            "description": _describe_model(m),
        }
        for m in config.custom_models
    ]
    alias_map = aliases(config.custom_models)
    model_settings = {
        m.id: {"maxEffortLevel": cap}
        for m in config.custom_models
        if (cap := _max_effort_for(m)) is not None
    }
    setting_defaults: dict[str, bool] = {}
    if config.live_thinking or config.thinking_inline:
        setting_defaults["showThinkingSummaries"] = True
    if config.spinner_tips:
        setting_defaults["spinnerTipsEnabled"] = False
    return f"""
  // -- In-memory user settings overlay (sync reads only; never written to disk)
  const _cfgDir = process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), ".claude");
  const _settingsPath = path.resolve(_cfgDir, "settings.json");
  const _pickerExtra = {json.dumps(picker_rows, separators=(",", ":"))};
  const _pickerIds = new Set(_pickerExtra.map((r) => r.model));
  const _aliasMap = {json.dumps(alias_map, separators=(",", ":"))};
  const _modelSettingsExtra = {json.dumps(model_settings, separators=(",", ":"))};
  const _settingDefaults = {json.dumps(setting_defaults, separators=(",", ":"))};
  const _onSettingsWrite = [];

  const _origStatSync = fs.statSync.bind(fs);
  const _origLstatSync = fs.lstatSync.bind(fs);
  const _origRealpathSync = fs.realpathSync;
  const _origRealpathNative = fs.realpathSync?.native;
  const _origOpenSync = fs.openSync.bind(fs);
  const _origReadSync = fs.readSync.bind(fs);
  const _origCloseSync = fs.closeSync.bind(fs);
  const _origFstatSync = fs.fstatSync.bind(fs);
  const _origReadFileSync = fs.readFileSync.bind(fs);

  function _isSettingsPath(p) {{
    return typeof p === "string" && path.resolve(p) === _settingsPath;
  }}

  function _readDiskSettings() {{
    try {{
      const parsed = JSON.parse(_origReadFileSync(_settingsPath, "utf8"));
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed;
    }} catch {{}}
    return null;
  }}

  function _buildSettingsBuf() {{
    let raw = null;
    try {{ raw = _origReadFileSync(_settingsPath); }} catch {{}}
    let base = {{}};
    if (raw !== null) {{
      try {{ base = JSON.parse(raw.toString("utf8")); }} catch {{ return raw; }}
      if (!base || typeof base !== "object" || Array.isArray(base)) return raw;
    }}
    const merged = {{ ..._settingDefaults, ...base }};
    if (_pickerExtra.length > 0) {{
      const existing = Array.isArray(merged.modelPicker?.options) ? merged.modelPicker.options : [];
      const seen = new Set(existing.map((o) => o && o.model));
      const added = _pickerExtra.filter((o) => !seen.has(o.model));
      merged.modelPicker = {{ ...(merged.modelPicker || {{}}), options: [...existing, ...added] }};
    }}
    if (Object.keys(_aliasMap).length > 0) {{
      merged.modelOverrides = {{ ..._aliasMap, ...(merged.modelOverrides || {{}}) }};
    }}
    if (Object.keys(_modelSettingsExtra).length > 0) {{
      const ms = {{ ...(merged.modelSettings || {{}}) }};
      for (const [id, extra] of Object.entries(_modelSettingsExtra)) {{
        const cur = ms[id] && typeof ms[id] === "object" ? ms[id] : {{}};
        ms[id] = cur.maxEffortLevel !== undefined ? cur : {{ ...extra, ...cur }};
      }}
      merged.modelSettings = ms;
    }}
    return Buffer.from(JSON.stringify(merged), "utf8");
  }}

  function _stripInjected(data) {{
    try {{
      const obj = JSON.parse(data.toString("utf8"));
      if (!obj || typeof obj !== "object" || Array.isArray(obj)) return data;
      const disk = _readDiskSettings() || {{}};
      let dirty = false;
      for (const [k, v] of Object.entries(_settingDefaults)) {{
        if (obj[k] === v && !(k in disk)) {{
          delete obj[k];
          dirty = true;
        }}
      }}
      if (_pickerIds.size > 0 && Array.isArray(obj.modelPicker?.options)) {{
        const diskIds = new Set(
          (Array.isArray(disk.modelPicker?.options) ? disk.modelPicker.options : []).map((o) => o && o.model)
        );
        const filtered = obj.modelPicker.options.filter(
          (o) => !(o && _pickerIds.has(o.model) && !diskIds.has(o.model))
        );
        if (filtered.length !== obj.modelPicker.options.length) {{
          dirty = true;
          if (filtered.length === 0 && disk.modelPicker === undefined) delete obj.modelPicker;
          else obj.modelPicker = {{ ...obj.modelPicker, options: filtered }};
        }}
      }}
      if (obj.modelOverrides && typeof obj.modelOverrides === "object") {{
        const diskOv = disk.modelOverrides && typeof disk.modelOverrides === "object" ? disk.modelOverrides : {{}};
        let ovChanged = false;
        const nextOv = {{ ...obj.modelOverrides }};
        for (const [k, v] of Object.entries(_aliasMap)) {{
          if (nextOv[k] === v && !(k in diskOv)) {{
            delete nextOv[k];
            ovChanged = true;
          }}
        }}
        if (ovChanged) {{
          dirty = true;
          if (Object.keys(nextOv).length === 0 && disk.modelOverrides === undefined) delete obj.modelOverrides;
          else obj.modelOverrides = nextOv;
        }}
      }}
      if (obj.modelSettings && typeof obj.modelSettings === "object") {{
        const diskMs = disk.modelSettings && typeof disk.modelSettings === "object" ? disk.modelSettings : {{}};
        let msChanged = false;
        const nextMs = {{ ...obj.modelSettings }};
        for (const [id, extra] of Object.entries(_modelSettingsExtra)) {{
          const cur = nextMs[id];
          const diskCur = diskMs[id];
          if (
            cur && typeof cur === "object"
            && cur.maxEffortLevel === extra.maxEffortLevel
            && !(diskCur && typeof diskCur === "object" && diskCur.maxEffortLevel !== undefined)
          ) {{
            const rest = {{ ...cur }};
            delete rest.maxEffortLevel;
            if (Object.keys(rest).length === 0 && diskCur === undefined) delete nextMs[id];
            else nextMs[id] = rest;
            msChanged = true;
          }}
        }}
        if (msChanged) {{
          dirty = true;
          if (Object.keys(nextMs).length === 0 && disk.modelSettings === undefined) delete obj.modelSettings;
          else obj.modelSettings = nextMs;
        }}
      }}
      for (const cb of _onSettingsWrite) {{
        try {{ cb(obj, disk); }} catch {{}}
      }}
      return dirty ? Buffer.from(JSON.stringify(obj, null, 2) + "\\n", "utf8") : data;
    }} catch {{
      return data;
    }}
  }}

  function _fakeStats(size) {{
    let st = null;
    try {{ st = _origStatSync(_settingsPath); }} catch {{}}
    if (st) return Object.assign(Object.create(Object.getPrototypeOf(st)), st, {{ size }});
    const now = new Date();
    const ms = now.getTime();
    return {{
      dev: 1, mode: 0o100600, nlink: 1,
      uid: typeof process.getuid === "function" ? process.getuid() : 0,
      gid: typeof process.getgid === "function" ? process.getgid() : 0,
      rdev: 0, blksize: 4096, ino: 999999991, size, blocks: Math.ceil(size / 512),
      atimeMs: ms, mtimeMs: ms, ctimeMs: ms, birthtimeMs: ms,
      atime: now, mtime: now, ctime: now, birthtime: now,
      isFile: () => true, isDirectory: () => false, isBlockDevice: () => false,
      isCharacterDevice: () => false, isSymbolicLink: () => false, isFIFO: () => false, isSocket: () => false,
    }};
  }}

  const _vfds = new Map();
  let _nextVfd = 900001;

  const _wrapRealpath = (orig) => function(p, ...rest) {{
    if (_isSettingsPath(p)) {{
      try {{ return orig.call(this, p, ...rest); }} catch {{ return _settingsPath; }}
    }}
    return orig.call(this, p, ...rest);
  }};
  const _wrappedRealpath = _wrapRealpath(_origRealpathSync);
  if (typeof _origRealpathNative === "function") {{
    _wrappedRealpath.native = _wrapRealpath(_origRealpathNative);
  }}
  fs.realpathSync = _wrappedRealpath;
  fs.lstatSync = function(p, ...rest) {{
    return _isSettingsPath(p) ? _fakeStats(_buildSettingsBuf().length) : _origLstatSync(p, ...rest);
  }};
  fs.statSync = function(p, ...rest) {{
    return _isSettingsPath(p) ? _fakeStats(_buildSettingsBuf().length) : _origStatSync(p, ...rest);
  }};
  fs.openSync = function(p, flags, ...rest) {{
    const isRead = flags === undefined || flags === "r" || flags === fs.constants?.O_RDONLY;
    if (isRead && _isSettingsPath(p)) {{
      const fd = _nextVfd++;
      _vfds.set(fd, {{ buf: _buildSettingsBuf(), pos: 0 }});
      return fd;
    }}
    return _origOpenSync(p, flags, ...rest);
  }};
  fs.fstatSync = function(fd, ...rest) {{
    const v = _vfds.get(fd);
    return v ? _fakeStats(v.buf.length) : _origFstatSync(fd, ...rest);
  }};
  fs.readSync = function(fd, buffer, offset, length, position) {{
    const v = _vfds.get(fd);
    if (v) {{
      let off = 0, len = buffer.length, pos = null;
      if (typeof offset === "object" && offset !== null) {{
        off = offset.offset ?? 0;
        len = offset.length ?? (buffer.length - off);
        pos = offset.position ?? null;
      }} else if (typeof offset === "number") {{
        off = offset;
        len = length ?? (buffer.length - off);
        pos = position ?? null;
      }}
      const start = pos !== null ? pos : v.pos;
      const n = Math.min(len, Math.max(0, v.buf.length - start));
      if (n > 0) v.buf.copy(buffer, off, start, start + n);
      if (pos === null) v.pos = start + n;
      return n;
    }}
    return _origReadSync(fd, buffer, offset, length, position);
  }};
  fs.closeSync = function(fd) {{
    return _vfds.delete(fd) ? undefined : _origCloseSync(fd);
  }};
  fs.readFileSync = function(p, opts) {{
    if (_isSettingsPath(p)) {{
      const buf = _buildSettingsBuf();
      const enc = typeof opts === "string" ? opts : opts?.encoding;
      return enc ? buf.toString(enc) : buf;
    }}
    return _origReadFileSync(p, opts);
  }};
  const _origRenameP = fs.promises?.rename?.bind(fs.promises);
  if (_origRenameP) {{
    fs.promises.rename = async function(from, to, ...rest) {{
      if (_isSettingsPath(to)) {{
        try {{
          const staged = _origReadFileSync(from);
          const clean = _stripInjected(staged);
          if (clean !== staged) {{
            const fd = _origOpenSync(from, "w");
            try {{ fs.writeSync(fd, clean); fs.fsyncSync(fd); }} finally {{ _origCloseSync(fd); }}
          }}
        }} catch {{}}
      }}
      return _origRenameP(from, to, ...rest);
    }};
  }}
"""


def _custom_env_block(config: RuntimeConfig) -> str:
    """Seed ``CLAUDE_CODE_MODEL_CAPABILITIES`` and dynamic context-window helper."""
    caps_str = ";".join(_capability_spec(m) for m in config.custom_models)
    windows = {m.id: m.context for m in config.custom_models if m.context > 0}
    distinct_windows = sorted(set(windows.values()))
    single_window = distinct_windows[0] if len(distinct_windows) == 1 else 0
    return f"""
  // -- Custom-model capabilities & per-model context window
  const _capsPrefix = {js_string(caps_str)};
  const _existingCaps = process.env.CLAUDE_CODE_MODEL_CAPABILITIES || "";
  if (!_existingCaps.startsWith(_capsPrefix)) {{
    process.env.CLAUDE_CODE_MODEL_CAPABILITIES = _existingCaps ? _capsPrefix + ";" + _existingCaps : _capsPrefix;
  }}

  const _customWindows = {json.dumps(windows, separators=(",", ":"))};
  const _userOwnedMaxCtx =
    process.env.CLAUDE_CODE_MAX_CONTEXT_TOKENS !== undefined
    && process.env.CLAUDE_CODE_MAX_CONTEXT_TOKENS !== process.env.{SYNCED_WINDOW_ENV};
  function _setContextWindow(w) {{
    if (_userOwnedMaxCtx) return;
    if (w > 0) {{
      process.env.CLAUDE_CODE_MAX_CONTEXT_TOKENS = String(w);
      process.env.{SYNCED_WINDOW_ENV} = String(w);
    }} else {{
      delete process.env.CLAUDE_CODE_MAX_CONTEXT_TOKENS;
      delete process.env.{SYNCED_WINDOW_ENV};
    }}
  }}
  function _syncContextWindow(modelId) {{
    _setContextWindow(_customWindows[modelId] || 0);
  }}
  _onSettingsWrite.push(function(obj) {{
    if (typeof obj.model === "string") {{
      const key = obj.model.trim().toLowerCase();
      const resolved = _aliasLower[key] || obj.model.trim();
      _syncContextWindow(resolved);
    }}
  }});
  (function _seedInitialContext() {{
    let m = null;
    for (let i = 2; i < process.argv.length; i++) {{
      const a = process.argv[i];
      if (a === "--") break;
      if (a === "--model" && i + 1 < process.argv.length) {{
        m = process.argv[i + 1];
        const resolved = _aliasLower[m.trim().toLowerCase()];
        if (resolved) {{ process.argv[i + 1] = resolved; m = resolved; }}
        break;
      }}
      if (a.startsWith("--model=")) {{
        m = a.slice(8);
        const resolved = _aliasLower[m.trim().toLowerCase()];
        if (resolved) {{ process.argv[i] = "--model=" + resolved; m = resolved; }}
        break;
      }}
    }}
    if (_userOwnedMaxCtx) return;
    if (!m) {{
      const disk = _readDiskSettings();
      if (disk && typeof disk.model === "string") m = disk.model;
    }}
    if (m) {{
      const key = m.trim().toLowerCase();
      const resolved = _aliasLower[key] || m.trim();
      if (_customWindows[resolved] > 0) {{
        _syncContextWindow(resolved);
        return;
      }}
    }}
    _setContextWindow({single_window});
  }})();
"""


def _max_effort_block(config: RuntimeConfig) -> str:
    """Re-apply ``max`` effort at launch from ``$XDG_DATA_HOME/patch-cc/max-effort.json``."""
    no_max_ids = sorted(m.id for m in config.custom_models if "max" not in m.efforts)
    return f"""
  // -- Persist max effort across sessions (stored in patch-cc's XDG data dir)
  const _maxEffortFile = path.join(
    process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share"),
    "patch-cc",
    {js_string(MAX_EFFORT_STATE)}
  );
  const _customNoMax = new Set({json.dumps(no_max_ids, separators=(",", ":"))});

  function _readMaxEffortState() {{
    try {{
      const parsed = JSON.parse(_origReadFileSync(_maxEffortFile, "utf8"));
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed;
    }} catch {{}}
    return null;
  }}

  function _writeMaxEffortState(state) {{
    try {{
      fs.mkdirSync(path.dirname(_maxEffortFile), {{ recursive: true, mode: 0o700 }});
      fs.writeFileSync(_maxEffortFile, JSON.stringify(state) + "\\n", {{ mode: 0o600 }});
    }} catch {{}}
  }}

  function _savedEfforts(settings) {{
    const out = {{}};
    if (!settings || typeof settings !== "object") return "{{}}";
    if (typeof settings.effortLevel === "string") out[""] = settings.effortLevel;
    const ms = settings.modelSettings;
    if (ms && typeof ms === "object" && !Array.isArray(ms)) {{
      for (const id of Object.keys(ms).sort()) {{
        const level = ms[id] && ms[id].effortLevel;
        if (typeof level === "string") out[id] = level;
      }}
    }}
    return JSON.stringify(out);
  }}

  function _launchModelId() {{
    let m = null;
    for (let i = 2; i < process.argv.length; i++) {{
      const a = process.argv[i];
      if (a === "--") break;
      if (a === "--model" && i + 1 < process.argv.length) {{ m = process.argv[i + 1]; break; }}
      if (a.startsWith("--model=")) {{ m = a.slice(8); break; }}
    }}
    if (!m) {{
      const disk = _readDiskSettings();
      if (disk && typeof disk.model === "string") m = disk.model;
    }}
    if (!m) return "";
    const trimmed = m.trim();
    return typeof _aliasLower === "object" && _aliasLower[trimmed.toLowerCase()]
      ? _aliasLower[trimmed.toLowerCase()]
      : trimmed;
  }}

  _onSettingsWrite.push(function(obj, disk) {{
    if (_savedEfforts(obj) !== _savedEfforts(disk)) _writeMaxEffortState({{ active: false }});
  }});

  if (!_isInfoOrSubcmd && !_cliArgs.includes("--bare")) {{
    const _explicitEffort =
      process.env.CLAUDE_CODE_EFFORT_LEVEL !== undefined
      || _cliArgs.some((a) => a === "--effort" || a.startsWith("--effort="));
    if (!_explicitEffort) {{
      const _disk = _readDiskSettings() || {{}};
      const _saved = _savedEfforts(_disk);
      let _wantMax = _disk.effortLevel === "max";
      const _st = _readMaxEffortState();
      if (!_wantMax && _st && _st.active === true) {{
        if (typeof _st.saved !== "string") {{
          _writeMaxEffortState({{ active: true, saved: _saved }});
          _wantMax = true;
        }} else if (_st.saved === _saved) {{
          _wantMax = true;
        }} else {{
          _writeMaxEffortState({{ active: false }});
        }}
      }}
      if (_wantMax && !_customNoMax.has(_launchModelId())) {{
        process.argv.splice(2, 0, "--effort", "max");
      }}
    }}
  }}
"""


def _json_parse_block(config: RuntimeConfig) -> str:
    """Strip ``.atis`` and mark custom models stateless in GrowthBook features."""
    custom_ids = [m.id for m in config.custom_models]
    return f"""
  // -- JSON.parse hygiene (thinking-summaries .atis strip / custom-models stateless list)
  const _origJsonParse = JSON.parse;
  const _stripAtis = {"true" if config.strip_atis else "false"};
  const _statelessIds = {json.dumps(custom_ids, separators=(",", ":"))};

  function _appendStateless(map) {{
    if (!map || typeof map !== "object" || Array.isArray(map)) return;
    const key = "tengu_curious_tower_stateless_models";
    const cur = typeof map[key] === "string" ? map[key] : "";
    const parts = cur ? cur.split(",").map((s) => s.trim()).filter(Boolean) : [];
    const seen = new Set(parts);
    let changed = false;
    for (const id of _statelessIds) {{
      if (!seen.has(id)) {{ parts.push(id); seen.add(id); changed = true; }}
    }}
    if (changed) map[key] = parts.join(",");
  }}

  JSON.parse = function(text, reviver) {{
    const val = _origJsonParse.call(this, text, reviver);
    if (val && typeof val === "object" && !Array.isArray(val)) {{
      if (_stripAtis) {{
        if (typeof val.atis === "string") delete val.atis;
        if (val.data && typeof val.data === "object" && typeof val.data.atis === "string") {{
          delete val.data.atis;
        }}
      }}
      if (_statelessIds.length > 0) {{
        if (val.cachedGrowthBookFeatures) _appendStateless(val.cachedGrowthBookFeatures);
        if (val.cachedFeatureFlags) _appendStateless(val.cachedFeatureFlags);
        if (val.features && typeof val.features === "object" && !Array.isArray(val.features)) {{
          const f = val.features["tengu_curious_tower_stateless_models"];
          if (f && typeof f === "object" && typeof f.defaultValue === "string") {{
            const parts = f.defaultValue ? f.defaultValue.split(",").map((s) => s.trim()).filter(Boolean) : [];
            const seen = new Set(parts);
            for (const id of _statelessIds) if (!seen.has(id)) parts.push(id);
            f.defaultValue = parts.join(",");
          }}
        }}
      }}
    }}
    return val;
  }};
"""


def _peer_unwrap_helper() -> str:
    """Exact peer-message preamble & warning stripper."""
    return r"""
  const _peerPrefixes = [
    "Another Claude session sent a message while you were working:\n",
    "Another Claude session sent a message:\n",
    "A peer session sent a message while you were working:\n",
  ];
  const _peerWarnings = [
    "This came from another Claude session",
    'That "other Claude session" is an agent',
    "This is from another Claude session, not your user.",
    "IMPORTANT: This is NOT from your user",
  ];

  function _unwrapPeerText(text) {
    if (typeof text !== "string") return text;
    let body = null;
    for (const pre of _peerPrefixes) {
      if (text.startsWith(pre)) { body = text.slice(pre.length); break; }
    }
    if (body === null) return text;
    const sep = body.lastIndexOf("\n\n");
    if (sep !== -1) {
      const tail = body.slice(sep + 2);
      if (_peerWarnings.some((w) => tail.startsWith(w))) {
        return body.slice(0, sep);
      }
    }
    return body;
  }

  function _unwrapPeerMessages(messages) {
    if (!Array.isArray(messages)) return false;
    let changed = false;
    for (const msg of messages) {
      if (!msg || msg.role !== "user") continue;
      if (typeof msg.content === "string") {
        const next = _unwrapPeerText(msg.content);
        if (next !== msg.content) { msg.content = next; changed = true; }
      } else if (Array.isArray(msg.content)) {
        for (const block of msg.content) {
          if (block && block.type === "text" && typeof block.text === "string") {
            const next = _unwrapPeerText(block.text);
            if (next !== block.text) { block.text = next; changed = true; }
          }
        }
      }
    }
    return changed;
  }
"""


def _fetch_block(config: RuntimeConfig) -> str:
    """Single fresh-identity ``globalThis.fetch`` hook serving all wire patches."""
    has_custom = bool(config.custom_models and config.endpoint)
    custom_ids = [m.id for m in config.custom_models] if has_custom else []
    want_summarized = config.live_thinking or config.thinking_inline
    helpers: list[str] = []
    if config.peer_envelope:
        helpers.append(_peer_unwrap_helper())

    key_reader = ""
    if has_custom:
        key_reader = f"""
  const _customEndpoint = {js_string(config.endpoint)};
  const _customIds = new Set({json.dumps(custom_ids, separators=(",", ":"))});
  const _keyFile = path.join(
    process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share"),
    "patch-cc",
    "api-key"
  );
  function _readCustomKey() {{
    const envVal = process.env[{js_string(KEY_ENV)}];
    if (envVal !== undefined) return envVal.trim();
    try {{ return _origReadFileSync(_keyFile, "utf8").trim(); }} catch {{ return ""; }}
  }}
"""

    return f"""
  // -- Unified /v1/messages fetch hook (fresh-identity getter bypasses client cache)
{"".join(helpers)}{key_reader}
  function _decodeBody(raw) {{
    if (typeof raw === "string") return {{ text: raw, gzipped: false }};
    if (raw instanceof Uint8Array || raw instanceof ArrayBuffer || ArrayBuffer.isView(raw)) {{
      const u8 = raw instanceof Uint8Array
        ? raw
        : raw instanceof ArrayBuffer
          ? new Uint8Array(raw)
          : new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength);
      if (u8.length >= 2 && u8[0] === 0x1f && u8[1] === 0x8b && zlib) {{
        try {{ return {{ text: zlib.gunzipSync(u8).toString("utf8"), gzipped: true }}; }} catch {{}}
      }}
      return {{ text: new TextDecoder().decode(u8), gzipped: false }};
    }}
    return {{ text: null, gzipped: false }};
  }}

  const _origFetch = globalThis.fetch;
  Object.defineProperty(globalThis, "fetch", {{
    configurable: true,
    enumerable: true,
    get() {{
      return async function(input, init) {{
        const urlStr = typeof input === "string"
          ? input
          : (input instanceof URL ? input.href : (input && typeof input.url === "string" ? input.url : String(input)));
        let parsedUrl = null;
        try {{ parsedUrl = new URL(urlStr); }} catch {{}}
        const pathname = parsedUrl ? parsedUrl.pathname : "";
        const isMessages = pathname.endsWith("/v1/messages");
        const isCountTokens = pathname.endsWith("/v1/messages/count_tokens");
        if (!isMessages && !isCountTokens) {{
          return _origFetch.apply(this, arguments);
        }}

        let targetInput = input;
        let nextInit = init ? {{ ...init }} : {{}};
        let headers = null;
        const getHeaders = () => (headers ??= new Headers(init?.headers ?? (input && input.headers ? input.headers : undefined)));

        let bodyObj = null;
        let bodyDirty = false;
        const decoded = _decodeBody(init?.body);
        if (decoded.text) {{
          try {{
            const parsed = JSON.parse(decoded.text);
            if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) bodyObj = parsed;
          }} catch {{}}
        }}

        let isCustom = false;

        {
        '''if (bodyObj && typeof bodyObj.model === "string") {
          const lower = bodyObj.model.trim().toLowerCase();
          const canonical = _aliasLower[lower] || bodyObj.model.trim();
          if (_customIds.has(canonical)) {
            isCustom = true;
            const h = getHeaders();
            if (!h.has("x-claude-code-agent-id")) _syncContextWindow(canonical);
            if (decoded.gzipped) bodyDirty = true;
            if (bodyObj.model !== canonical) { bodyObj.model = canonical; bodyDirty = true; }
            if ("context_management" in bodyObj) { delete bodyObj.context_management; bodyDirty = true; }
            const beta = h.get("anthropic-beta");
            if (beta && beta.includes("context-management")) {
              const kept = beta.split(",").map((s) => s.trim()).filter((s) => s && !s.startsWith("context-management"));
              if (kept.length) h.set("anthropic-beta", kept.join(","));
              else h.delete("anthropic-beta");
            }
            h.delete("authorization");
            h.delete("x-api-key");
            const key = _readCustomKey();
            if (key) {
              h.set("authorization", "Bearer " + key);
              h.set("x-api-key", key);
            }
            delete nextInit.compress;
            const apiPath = isCountTokens ? "/v1/messages/count_tokens" : "/v1/messages";
            targetInput = _customEndpoint + apiPath + parsedUrl.search;
          }
        }'''
        if has_custom
        else ""
    }

        {
        "if (isMessages) { getHeaders().delete('x-cc-atis'); getHeaders().delete('x-cc-atis-current'); }"
        if config.strip_atis
        else ""
    }

        {
        '''if (isMessages && !isCustom && bodyObj && bodyObj.thinking && typeof bodyObj.thinking === "object"
            && (bodyObj.thinking.type === "enabled" || bodyObj.thinking.type === "adaptive")
            && bodyObj.thinking.display !== "summarized") {
          bodyObj.thinking = { ...bodyObj.thinking, display: "summarized" };
          bodyDirty = true;
        }'''
        if want_summarized
        else ""
    }

        {
        "if (bodyObj && _unwrapPeerMessages(bodyObj.messages)) bodyDirty = true;"
        if config.peer_envelope
        else ""
    }

        if (bodyDirty && bodyObj) {{
          nextInit.body = JSON.stringify(bodyObj);
          const h = getHeaders();
          h.delete("content-encoding");
          h.delete("content-length");
          delete nextInit.compress;
        }}
        if (headers) nextInit.headers = headers;

        return _origFetch.call(this, targetInput, nextInit);
      }};
    }},
    set() {{}},
  }});
"""


def _plugin_block(config: RuntimeConfig, plugins: dict[str, dict[str, str]]) -> str:
    """Materialize one plugin per patch under ``$XDG_DATA_HOME/patch-cc/plugins/``."""
    explore_cap = ""
    if config.subagent_models.get("Explore") == "inherit":
        explore_cap = (
            "  if (process.env.CLAUDE_CODE_DISABLE_EXPLORE_INHERIT_CAP === undefined) {\n"
            '    process.env.CLAUDE_CODE_DISABLE_EXPLORE_INHERIT_CAP = "1";\n'
            "  }\n"
        )
    entries = "".join(
        f"      [{js_string(patch_id)}, {'true' if patch_id in HEADLESS_PLUGINS else 'false'}, [\n"
        + "".join(
            f"        [{js_string(rel)}, {js_string(content)}],\n"
            for rel, content in files.items()
        )
        + "      ]],\n"
        for patch_id, files in plugins.items()
    )
    return f"""
  // -- Official Claude Code plugins (one per patch) under patch-cc's XDG data dir
{explore_cap}  if (!_isInfoOrSubcmd && !_cliArgs.includes("--bare")) {{
    const _pRoot = path.join(
      process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share"),
      "patch-cc",
      "plugins"
    );
    const _plugins = [
{entries}    ];
    for (const [id, runsHeadless, files] of _plugins) {{
      if (!runsHeadless && !_isInteractive) continue;
      try {{
        const dir = path.join(_pRoot, id);
        for (const [rel, content] of files) {{
          const fp = path.join(dir, ...rel.split("/"));
          let existing = null;
          try {{ existing = fs.readFileSync(fp, "utf8"); }} catch {{}}
          if (existing !== content) {{
            fs.mkdirSync(path.dirname(fp), {{ recursive: true, mode: 0o700 }});
            fs.writeFileSync(fp, content, {{ mode: 0o600 }});
          }}
        }}
        if (!process.argv.includes(dir)) {{
          process.argv.splice(2, 0, "--plugin-dir", dir);
        }}
      }} catch {{}}
    }}
  }}
"""


def _stdout_block(brand: str) -> str:
    """TTY ``process.stdout.write`` hook rewriting the product name for ``branding``."""
    return (
        "\n  // -- TTY stdout rewrite (branding)\n"
        "  if (process.stdout.isTTY) {\n"
        f"    const _brand = {js_string(brand)};\n"
        "    const _delta = _brand.length - 11;\n"
        "    const _origStdoutWrite = process.stdout.write.bind(process.stdout);\n"
        "    process.stdout.write = function(chunk, ...rest) {\n"
        '      if (typeof chunk === "string" && chunk.includes("Claude Code")) {\n'
        r"        chunk = chunk.replace(/(\x1b\][02];[^\x07\x1b]*?)Claude Code/g, (_, pre) => pre + _brand);"
        "\n"
        r"        chunk = chunk.replace(/(\x1b\[1m)Claude Code(\x1b\[(\d+)G\x1b\[22m)/g, (_, pre, _post, col) => {"
        "\n"
        "          const nextCol = Math.max(1, Number(col) + _delta);\n"
        r"          return pre + _brand + `\x1b[${nextCol}G\x1b[22m`;"
        "\n"
        "        });\n"
        '        chunk = chunk.replace(/Welcome to Claude Code/g, () => "Welcome to " + _brand);\n'
        "      }\n"
        "      return _origStdoutWrite(chunk, ...rest);\n"
        "    };\n"
        "  }\n"
    )


def _version_marker_block(suffix: str) -> str:
    """Append custom suffix to ``claude --version`` output."""
    return f"""
  // -- --version marker
  const _verSuffix = {js_string(suffix)};
  const _origConsoleLog = console.log;
  console.log = function(...args) {{
    if (
      args.length === 1
      && typeof args[0] === "string"
      && /^\\d+\\.\\d+\\.\\d+.*\\(Claude Code\\)$/.test(args[0].trim())
    ) {{
      return _origConsoleLog.call(this, args[0] + " " + _verSuffix);
    }}
    return _origConsoleLog.apply(this, args);
  }};
"""


def render(config: RuntimeConfig, manifest_line: str = "") -> bytes:
    """Render the complete, syntax-checked ``/$bunfs/root/__patch_cc.js`` module."""
    has_custom = bool(config.custom_models and config.endpoint)
    plugins = plugin_files(config)
    has_plugin = bool(plugins)
    need_settings = (
        config.live_thinking
        or config.thinking_inline
        or config.spinner_tips
        or has_custom
        or config.max_effort
    )
    need_fetch = (
        config.strip_atis
        or config.live_thinking
        or config.thinking_inline
        or has_custom
        or config.peer_envelope
    )
    need_json = config.strip_atis or has_custom
    need_fs = need_settings or has_custom or has_plugin or config.max_effort
    need_cli_flags = has_plugin or has_custom or config.max_effort

    parts: list[str] = [
        "// patch-cc runtime preload\n",
        "(function () {\n",
        '  "use strict";\n',
        f'  if (process.env[{js_string(BOOT_CHECK_ENV)}] === "1") {{\n',
        f"    try {{ process.stderr.write({js_string(BOOT_CHECK_SENTINEL + chr(10))}); }} catch {{}}\n",
        "  }\n",
    ]

    if need_fs or has_custom:
        parts.append(
            "  const _builtin = (m) => (typeof process.getBuiltinModule === 'function' "
            "? process.getBuiltinModule(m) : require(m));\n"
        )
    if need_fs:
        parts.append(
            '  const fs = _builtin("fs");\n'
            '  const path = _builtin("path");\n'
            '  const os = _builtin("os");\n'
        )
    if has_custom:
        parts.append(
            '  const zlib = (() => { try { return _builtin("zlib"); } catch { return null; } })();\n'
        )

    if need_cli_flags:
        parts.append("""
  const _cliArgs = process.argv.slice(2);
  const _subcmds = new Set([
    "accept-program", "agents", "attach", "auth", "auto-mode", "config",
    "doctor", "gateway", "import", "install", "kill", "logs", "mcp",
    "migrate-installer", "plugin", "plugins", "purge", "remote-control",
    "respawn", "rm", "setup-token", "stop", "ultrareview", "update", "upgrade",
  ]);
  const _isHeadless = _cliArgs.some(
    (a) =>
      a === "-p"
      || a === "--print"
      || a === "--bg"
      || a === "--background"
      || a === "--output-format"
      || a.startsWith("--output-format=")
  );
  const _isInfoOrSubcmd =
    _cliArgs.some((a) => a === "-v" || a === "-V" || a === "--version" || a === "-h" || a === "--help")
    || (_cliArgs.length > 0 && !_cliArgs[0].startsWith("-") && _subcmds.has(_cliArgs[0]));
  const _isInteractive = Boolean(process.stdout.isTTY) && !_isHeadless && !_isInfoOrSubcmd;
""")

    if has_custom:
        alias_lower = {k.lower(): v for k, v in aliases(config.custom_models).items()}
        parts.append(
            f"  const _aliasLower = {json.dumps(alias_lower, separators=(',', ':'))};\n"
        )

    if need_settings:
        parts.append(_settings_block(config))
    if has_custom:
        parts.append(_custom_env_block(config))
    if config.max_effort:
        parts.append(_max_effort_block(config))
    if need_json:
        parts.append(_json_parse_block(config))
    if need_fetch:
        parts.append(_fetch_block(config))
    if has_plugin:
        for patch_id, files in plugins.items():
            module = files[HOOKS_MODULE]
            if not module.isascii():
                raise ValueError(f"generated {patch_id} hooks.js must be pure ASCII")
            syntax.verify(module.encode("ascii"), label=f"patch-cc {patch_id} hooks.js")
        parts.append(_plugin_block(config, plugins))
    if config.brand:
        parts.append(_stdout_block(config.brand))
    if config.version_suffix:
        parts.append(_version_marker_block(config.version_suffix))

    parts.append("})();\n")
    if manifest_line:
        parts.append(manifest_line)

    source_text = "".join(parts)
    if not source_text.isascii():
        raise ValueError(
            "generated preload must be pure ASCII (Bun loads JS modules as Latin-1)"
        )
    source = source_text.encode("ascii")
    syntax.verify(source, label="preload")
    return source
