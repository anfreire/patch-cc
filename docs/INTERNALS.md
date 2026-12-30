# Internals

How patch-cc gets from a pristine Claude Code binary to a patched one — across
both **Bun AOT (`BUNAOT01`, `2.1.339+`)** and **pre-AOT JS+bytecode** builds.

## The shape of a native Claude binary

Claude Code ships as a [Bun](https://bun.sh) single-file executable. The app
payload is embedded in a dedicated section:

- **Linux**: an ELF64 section named `.bun`
- **macOS**: a Mach-O `__BUN,__bun` section (single-segment builds) or
  `__BUN,__bun_data` spanning into `__BUN_CODE` and `__BUN_DATA` (split AOT
  builds, from `2.1.347`)
- **Windows**: a PE `.bun` section (not supported here)

Inside that section is a *Bun module graph*: a flat arena of payloads, a module
table describing them, optional flag-gated records, `compileExecArgv`, a
32-byte offsets struct, and a 15-byte trailer:

```
.bun section
└── [u64 size prefix]
    └── Bun blob
        ├── payload arena       AOT image (BUNAOT01 on >= 2.1.339) and/or
        │                       module payloads (names, contents, bytecode, …)
        ├── module table        N records × 52 bytes
        ├── tail records        flag-gated (source hashes, internal bytecode, …)
        ├── compileExecArgv     space-separated Bun runtime flags
        ├── offsets struct      32 bytes: byteCount, modulesPtr, entryId, argvPtr, flags
        └── "\n---- Bun! ----\n" 15-byte trailer
```

Every pointer is a `(u32 offset, u32 length)` pair relative to the blob start,
and Bun reads a payload *through* its pointer — bytes nothing points at are
ignored. A module record is six such pairs — `name`, `contents`, `sourcemap`,
`bytecode`, `moduleInfo`, `bytecodeOriginPath` — followed by four `u8` flags
(`encoding`, `loader`, `moduleFormat`, `side`).

Code: [src/patch_cc/bun/blob.py](../src/patch_cc/bun/blob.py).

### Bun AOT (`BUNAOT01`, `2.1.339+`)

Starting with Claude Code `2.1.339`, Bun compiles Claude's JavaScript bundle
ahead-of-time into a native machine-code image inside the `.bun` arena rather
than shipping JS source modules. The blob carries `FLAG_AOT` (`1 << 14`) and
places a `BUNAOT01` header inside the arena (at blob offset `0x3FF8`, which is
page-aligned `0x4000` after the 8-byte section size prefix):

- `+0x38` (`u64`): expected load virtual address of the AOT image on Linux,
  used to resolve pointers in the 24-byte `WTF::StringImpl` table (`0` on
  Mach-O, where strings use relative offsets instead).
- `+0x59` (`u8`, `no_compile_function_source`): blocks runtime JS compilation
  when non-zero.
- `+0x5C` (`u8`, `compile_inspector`): enables runtime preload/compilation
  support when set to `1`.
- `+0xD0`, `+0xD8`, `+0xF8` (`(u32 rel_off, u32 byte_len)`): string table
  descriptors used by `custom-models` collision discovery to enumerate Claude's
  built-in model IDs and aliases without needing JS source. When `+0x38` is
  non-zero (Linux), `+0xF8` holds 24-byte `WTF::StringImpl` records; when
  `+0x38` is `0` (macOS), `+0xF8` holds 8-byte `ImageStringRecord` records
  indexing the `+0xD8` text pool and `+0xD0` overflow `u32` table.

## The rule: never move a pristine byte

Bun's standalone format evolves quietly between releases — chaining new
flag-gated records after the module table (`2.1.246`, `2.1.248`, `2.1.269`) and
adding AOT code/rodata segments mapped at fixed virtual addresses (`2.1.339`).
Any rewriter that compacts or re-lays the arena has to chase every pointer in
records it has never seen.

So `blob.append_preload` **never moves a pristine byte** and **never edits an
existing Claude module**:

1. Copy the entire pristine arena verbatim in place.
   - On `BUNAOT01` builds, first validate the pristine header layout (`+0x59 == 1`,
     `+0x5C == 0`, and a valid `+0xF8` string table as described above) —
     refusing cleanly if a future Bun release shifts header fields — then flip
     only those two header bytes in place (`+0x59 = 0`, `+0x5C = 1`), unlocking
     Bun's embedded `--preload` loader without touching any AOT machine code or
     rodata.
2. Append one new virtual module payload after the arena (NUL-terminated):
   - name: `/$bunfs/root/__patch_cc.js`
   - contents: the rendered, tree-sitter-verified preload source (plus the v2
     manifest comment line).
3. Copy the existing module table verbatim, shifted by a multiple of `ALIGN`
   (128 bytes) so JSC's in-place deserialization phase holds, and append one
   new 52-byte module record (`loader = 1`, JS) pointing at the appended name
   and contents. Every existing module keeps its original `contents`,
   `bytecode`, and `moduleInfo` untouched.
4. Copy every tail record after the module table verbatim. If bit 5
   (`FLAG_HAS_SOURCE_HASHES`) is set, append one zero `u32` hash word (`0` =
   "compute on demand") for the newly appended preload module right after the
   existing hash array.
5. Append `--preload=/$bunfs/root/__patch_cc.js` (space-separated) to
   `compileExecArgv` (preserving any existing flags), clear bit 4
   (`FLAG_SOURCE_TEXT_CONTIGUOUS`) so Bun does not assume every module's source
   sits in one contiguous range, preserve every other `flags` bit verbatim, and
   update `offsets` (`byteCount`, `modulesPtr`, `argvPtr`).

The same mechanism works identically on **both** Bun AOT (`2.1.339+`) and
legacy JS+bytecode (`2.1.314`–`2.1.337`) builds. Because no Claude module is
modified, zero bytecode is unlinked, zero AOT code is invalidated, and the
patched binary grows by only a few kilobytes.

## Writing it back

### Linux (ELF64)

`.bun` is the last allocated ELF section; only non-allocated metadata
(`.comment`, `.symtab`, `.strtab`, `.shstrtab`) follows it. patch-cc rewrites
the ELF bytes in place ([src/patch_cc/bun/elf.py](../src/patch_cc/bun/elf.py))
rather than rebuilding through LIEF (which relocates `.bun` to match its VA and
inflates a ~250 MB binary past 700 MB).

Both Bun ELF layouts are handled uniformly:

- **Classic (`<= 2.1.337`):** one `PT_LOAD` segment encloses `.bun`. Growing
  `.bun` at its tail extends that `PT_LOAD`'s `filesz`/`memsz`.
- **Bun AOT (`>= 2.1.339`):** `.bun` is spanned by one `PT_BUN_AOT`
  (`0x6FB00002`) descriptor segment plus three contiguous `PT_LOAD` segments:
  AOT rodata (`R`), AOT machine code (`RX`), and trailing data/assets/module
  table (`R`). Growing `.bun` at its tail extends **only** the trailing
  `PT_LOAD` and `PT_BUN_AOT` — the pinned rodata and executable AOT segments
  stay at their exact original file offsets and virtual addresses.

In both layouts:

1. Splice the new, slightly larger `.bun` blob over the old bytes at `.bun`'s
   original file offset.
2. Shift `e_shoff`, `e_phoff` (if past `.bun`), and trailing non-alloc
   sections by the delta rounded up to their strictest alignment.
3. Grow the tail segment(s) whose end coincides with `.bun`'s end.

Guards refuse anything unexpected: allocated sections after `.bun`, growth into
a header table, an unrelated spanning segment, or a misaligned `PT_LOAD` shift.

### macOS (Mach-O)

The blob starts at `__BUN`'s first section and runs for its `u64` size prefix
across contiguous `__BUN*` sections in both file offset and virtual address
([src/patch_cc/bun/macho.py](../src/patch_cc/bun/macho.py)). Single-segment
builds (`<= 2.1.346`) hold it in `__BUN,__bun`; split AOT builds (`>= 2.1.347`)
spread it across `__BUN,__bun_data` (header and rodata),
`__BUN_CODE,__bun_code` (AOT machine code), and `__BUN_DATA,__bun_data`
(trailing data, module table, and trailer), analogous to Linux's `PT_LOAD`
trio.

Both layouts follow one rule: read the span straight from the file, refuse if
any section follows the tail inside its segment or any non-`__LINKEDIT` segment
follows it, grow only the tail segment page-aligned via LIEF when the new blob
exceeds its existing page slack (shifting `__LINKEDIT` and every load command
that references it while leaving earlier segments untouched), splice the new
blob over the old bytes at its original offset, and apply an ad-hoc `codesign`
(mandatory on Apple Silicon).

## The manifest

Every patched binary ends its embedded `/$bunfs/root/__patch_cc.js` module with
one JSON comment line recording exactly what landed:

```js
//patch-cc {"v":2,"tool":"<version>","patches":[...],"custom_models":{...},"subagent_models":{...},"suffix":...}
```

Every key after `patches` is declared once via `Patch.setting` so the manifest,
selection cache (`~/.cache/patch-cc/selection.json`), and menu cannot disagree.
`read_manifest` checks the embedded preload module first and falls back to the
entry module so binaries patched by v1 are still recognised as patched rather
than mistaken for pristine originals.

## Safety

- **Pristine backups:** Before the first patch of a version, the untouched
  binary is staged atomically into `~/.local/share/patch-cc/backups/<version>.orig`.
  `patch-cc restore` copies it back verbatim.
- **No stacking:** Patching always starts from the pristine backup. Attempting
  to patch an already-patched binary with no pristine backup is refused
  outright.
- **Syntax gate:** Every generated preload module (and each patch plugin's
  `hooks/hooks.js`) is checked pure-ASCII and parsed from scratch via
  tree-sitter ([src/patch_cc/syntax.py](../src/patch_cc/syntax.py)) before
  touching disk.
- **AOT header validation:** On `BUNAOT01` builds, `blob.append_preload()`
  checks `+0x59 == 1`, `+0x5C == 0`, and the `+0xF8` string table bounds before
  flipping any byte, turning a future header shift into a clean refusal.
- **Byte-exact verification:** After staging the rewritten binary,
  `container.verify()` ([src/patch_cc/bun/container.py](../src/patch_cc/bun/container.py))
  re-parses it from disk and asserts:
  - the pristine arena is byte-identical in place (save the two `BUNAOT01`
    unlock bytes on AOT builds),
  - every pre-existing module record is untouched,
  - the appended preload record carries the exact name and payload written,
  - the tail (less the inserted zero hash word, if hashed) matches verbatim,
  - `flags` (less bit 4), `entry_point_id`, and `compileExecArgv` match what
    was constructed.
- **Staged boot verification (`apply`, menu, and `doctor`):** Before
  `container.write()` replaces the installed binary with `os.replace`,
  `container.boot_verify()` executes `<staged> --version` with
  `PATCH_CC_BOOT_CHECK=1`, proving the staged binary exits 0 and that Bun
  actually loaded and executed `/$bunfs/root/__patch_cc.js` (emitting the
  `__PATCH_CC_PRELOAD_OK__` sentinel on stderr even if `version-marker` is
  disabled). A failed boot unlinks the staged file and leaves the installed
  binary untouched. `patch-cc doctor` runs the same check plus verifies
  `version-marker`'s suffix in stdout.
