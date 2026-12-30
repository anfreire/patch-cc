"""Read and rewrite the Bun standalone-executable blob.

Layout of the blob (little-endian throughout)::

    [ arena: AOT image (on Bun AOT builds) and/or module payloads            ]
    [ module table: N records of `RECORD` bytes                              ]
    [ tail: flag-gated records (source hashes, ...), compileExecArgv, pad    ]
    [ 32-byte offsets struct                                                 ]
    [ 15-byte "\\n---- Bun! ----\\n" trailer                                  ]

Every pointer is a ``(u32 offset, u32 length)`` pair relative to the start of
the blob, and Bun reads a payload *through* its pointer; bytes nothing points
at are ignored. That is the loader's contract, and it is the only thing the
rewrite rides.

Nothing pristine moves. Rather than rewriting Claude's own modules (which carry
no JS source at all on Bun AOT builds, and carry precompiled bytecode on older
builds), :func:`append_preload` leaves every existing payload and module record
where it was and appends one self-contained virtual module
(``/$bunfs/root/__patch_cc.js``), wired into ``compileExecArgv`` via
``--preload``. On AOT builds (``BUNAOT01``), the two header bytes that gate
``--preload`` are flipped in place so Bun loads the embedded module before the
compiled app starts.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass

from .errors import BunError

TRAILER = b"\n---- Bun! ----\n"
OFFSETS_SIZE = 32
#: Bytecode, and the payloads JSC reads in place, sit on a 128-byte phase of the
#: blob offset (the section's 8-byte size prefix makes that file alignment). The
#: table and everything after it are shifted by a multiple of this, so no phase
#: changes; the arena is never shifted at all.
ALIGN = 128
#: A module record: six ``(u32 offset, u32 length)`` pairs -- name, contents,
#: sourcemap, bytecode, moduleInfo, bytecodeOriginPath -- then four ``u8``
#: flags: encoding, loader, moduleFormat, side. Proved against the artifact by
#: :func:`parse`: the table is a whole number of records and every pair points
#: into the arena, which a record of another size cannot satisfy by accident.
RECORD = 52
NAME = 0 * 8
CONTENTS = 1 * 8
BYTECODE = 3 * 8
LOADER = RECORD - 4 + 1
#: ``flags`` bits this code has an opinion on. Every other bit travels verbatim.
FLAG_SOURCE_TEXT_CONTIGUOUS = 1 << 4
FLAG_HAS_SOURCE_HASHES = 1 << 5
FLAG_AOT = 1 << 14

#: Bun AOT image header inside the arena (Claude Code >= 2.1.339).
AOT_MAGIC = b"BUNAOT01"
AOT_PAGE_OFFSET = 0x3FF8
AOT_HEADER_MIN = 0x100
#: Expected load VA of the AOT header (u64) on Linux; 0 on Mach-O, where
#: ``+0xF8`` holds 8-byte ``ImageStringRecord`` entries instead of 24-byte
#: ``WTF::StringImpl`` structs.
AOT_OFF_VA = 0x38
#: Header flag bytes that block ``--preload`` on compiled builds:
#: ``+0x59`` = ``no_compile_function_source`` (pristine 1 -> clear to 0),
#: ``+0x5c`` = ``compile_inspector`` (pristine 0 -> set to 1).
AOT_OFF_NO_COMPILE_FUNCTION_SOURCE = 0x59
AOT_OFF_COMPILE_INSPECTOR = 0x5C
AOT_PRISTINE_NO_COMPILE_FUNCTION_SOURCE = 1
AOT_PRISTINE_COMPILE_INSPECTOR = 0
#: ``(u32 rel_off, u32 byte_len)`` descriptors inside the ``BUNAOT01`` header:
#: overflow ``u32`` table, string text pool, and string-record table.
AOT_OFF_STRING_OVERFLOW = 0xD0
AOT_OFF_STRING_TEXT = 0xD8
AOT_OFF_STRING_IMPLS = 0xF8

#: The single virtual module patch-cc embeds in the blob and runs via --preload.
PRELOAD_NAME = b"/$bunfs/root/__patch_cc.js"
PRELOAD_FLAG = b"--preload=" + PRELOAD_NAME


class BlobError(BunError):
    """The section is not a Bun blob this code can read or rewrite."""


@dataclass(slots=True)
class Module:
    index: int
    name: tuple[int, int]
    contents: tuple[int, int]
    bytecode: tuple[int, int]
    loader: int


@dataclass(slots=True)
class Blob:
    data: bytes
    modules: list[Module]
    table_off: int
    table_len: int
    argv_ptr: tuple[int, int]
    entry_point_id: int
    flags: int
    offsets_at: int

    @property
    def table_end(self) -> int:
        return self.table_off + self.table_len

    @property
    def hashes_at(self) -> int | None:
        """Where the per-module source-hash words start, or ``None`` if none."""
        return self.table_end if self.flags & FLAG_HAS_SOURCE_HASHES else None

    def payload(self, rng: tuple[int, int]) -> bytes:
        off, length = rng
        return self.data[off : off + length]

    def entry_module(self) -> Module:
        """The module Bun runs, as the container declares it (``entry_point_id``)."""
        return self.modules[self.entry_point_id]

    def js_modules(self) -> list[Module]:
        """Every module sharing the entry module's loader."""
        loader = self.entry_module().loader
        return [m for m in self.modules if m.loader == loader]

    def aot_offset(self) -> int | None:
        """Offset of the ``BUNAOT01`` header inside the arena, or ``None``."""
        end = self.table_off
        if (
            AOT_PAGE_OFFSET + AOT_HEADER_MIN <= end
            and self.data[AOT_PAGE_OFFSET : AOT_PAGE_OFFSET + len(AOT_MAGIC)]
            == AOT_MAGIC
        ):
            return AOT_PAGE_OFFSET
        if not (self.flags & FLAG_AOT):
            return None
        found = self.data.find(AOT_MAGIC, 0, end)
        if found == -1 or found + AOT_HEADER_MIN > end:
            return None
        return found

    @property
    def is_aot(self) -> bool:
        return self.aot_offset() is not None

    def preload_module(self) -> Module | None:
        """The embedded patch-cc preload module, if this blob already carries one."""
        for module in reversed(self.modules):
            if self.payload(module.name) == PRELOAD_NAME:
                return module
        return None

    def preload_source(self) -> bytes | None:
        """Source bytes of the embedded preload module, or ``None``."""
        module = self.preload_module()
        return None if module is None else self.payload(module.contents)

    def aot_strings(self) -> Iterator[bytes]:
        """Yield 8-bit strings from the ``BUNAOT01`` string table."""
        aot_off = self.aot_offset()
        if aot_off is None:
            return
        view = memoryview(self.data)[aot_off : self.table_off]
        table = _aot_string_table(view)
        if table is None:
            return
        limit = len(view)
        impls_rel, impls_len = table.impls
        if table.aot_va:
            for pos in range(impls_rel, impls_rel + impls_len, 24):
                _refcnt, length, ptr, hf, _pad = struct.unpack_from("<IIQII", view, pos)
                if length == 0 or not (hf & 4):
                    continue
                rel = ptr - table.aot_va
                if 0 <= rel <= limit - length:
                    yield bytes(view[rel : rel + length])
            return

        txt_rel, txt_len = table.text
        ovf_rel, ovf_len = table.overflow
        ovf_words = ovf_len // 4
        for pos in range(impls_rel, impls_rel + impls_len, 8):
            rng, hf = struct.unpack_from("<II", view, pos)
            if hf == 0 or hf & (1 << 24):
                continue
            length, off = rng & 0xFF, rng >> 8
            if length == 0:
                idx = off
                if idx >= ovf_words:
                    continue
                (word,) = struct.unpack_from("<I", view, ovf_rel + idx * 4)
                length, off = word & 0xFF, word >> 8
                if length == 0:
                    if idx + 2 >= ovf_words:
                        continue
                    off, length = struct.unpack_from(
                        "<II", view, ovf_rel + (idx + 1) * 4
                    )
            if length and off + length <= txt_len:
                yield bytes(view[txt_rel + off : txt_rel + off + length])


@dataclass(slots=True)
class _AotStringTable:
    aot_va: int
    impls: tuple[int, int]
    text: tuple[int, int] = (0, 0)
    overflow: tuple[int, int] = (0, 0)


def _in_bounds(
    rel: int, length: int, limit: int, stride: int = 1, *, allow_empty: bool = False
) -> bool:
    if length == 0:
        return allow_empty and rel <= limit
    return rel > 0 and length % stride == 0 and rel + length <= limit


def _aot_string_table(view: memoryview) -> _AotStringTable | None:
    limit = len(view)
    if limit < AOT_HEADER_MIN:
        return None
    (aot_va,) = struct.unpack_from("<Q", view, AOT_OFF_VA)
    impls_rel, impls_len = struct.unpack_from("<II", view, AOT_OFF_STRING_IMPLS)
    if aot_va:
        if not _in_bounds(impls_rel, impls_len, limit, 24):
            return None
        return _AotStringTable(aot_va=aot_va, impls=(impls_rel, impls_len))
    ovf_rel, ovf_len = struct.unpack_from("<II", view, AOT_OFF_STRING_OVERFLOW)
    txt_rel, txt_len = struct.unpack_from("<II", view, AOT_OFF_STRING_TEXT)
    if (
        not _in_bounds(impls_rel, impls_len, limit, 8)
        or not _in_bounds(txt_rel, txt_len, limit)
        or not _in_bounds(ovf_rel, ovf_len, limit, 4, allow_empty=True)
    ):
        return None
    return _AotStringTable(
        aot_va=0,
        impls=(impls_rel, impls_len),
        text=(txt_rel, txt_len),
        overflow=(ovf_rel, ovf_len),
    )


def parse(data: bytes) -> Blob:
    """Parse a raw Bun blob (already unwrapped from its container section)."""
    if len(data) < OFFSETS_SIZE + len(TRAILER):
        raise BlobError("blob is too small to hold offsets and trailer")
    if data[-len(TRAILER) :] != TRAILER:
        raise BlobError("missing Bun trailer -- not a Bun standalone payload")

    offsets_at = len(data) - len(TRAILER) - OFFSETS_SIZE
    (byte_count,) = struct.unpack_from("<Q", data, offsets_at)
    table_off, table_len = struct.unpack_from("<II", data, offsets_at + 8)
    (entry_point_id,) = struct.unpack_from("<I", data, offsets_at + 16)
    argv_ptr = struct.unpack_from("<II", data, offsets_at + 20)
    (flags,) = struct.unpack_from("<I", data, offsets_at + 28)

    if byte_count != offsets_at:
        raise BlobError(
            f"offsets struct counts {byte_count} bytes before it where "
            f"{offsets_at} lie; not a layout this code knows"
        )
    if table_len % RECORD or table_off + table_len > offsets_at:
        raise BlobError(
            f"module table [{table_off}:{table_off + table_len}] is not a whole "
            f"number of {RECORD}-byte records inside the blob; not a layout "
            "this code knows"
        )
    modules: list[Module] = []
    for index in range(table_len // RECORD):
        base = table_off + index * RECORD
        for at in range(0, RECORD - 4, 8):
            off, length = struct.unpack_from("<II", data, base + at)
            if length and off + length > table_off:
                raise BlobError(
                    f"module {index} names a payload [{off}:{off + length}] past "
                    f"the module table at {table_off}; the record layout does "
                    "not fit"
                )
        modules.append(
            Module(
                index=index,
                name=struct.unpack_from("<II", data, base + NAME),
                contents=struct.unpack_from("<II", data, base + CONTENTS),
                bytecode=struct.unpack_from("<II", data, base + BYTECODE),
                loader=data[base + LOADER],
            )
        )
    if not modules:
        raise BlobError("Bun blob contains no modules")
    if entry_point_id >= len(modules):
        raise BlobError(
            f"entry point id {entry_point_id} is past the end of the "
            f"{len(modules)}-module table"
        )
    table_end = table_off + table_len
    if flags & FLAG_HAS_SOURCE_HASHES and table_end + 4 * len(modules) > offsets_at:
        raise BlobError("the source-hash record runs past the offsets struct")

    return Blob(
        data=data,
        modules=modules,
        table_off=table_off,
        table_len=table_len,
        argv_ptr=argv_ptr,
        entry_point_id=entry_point_id,
        flags=flags,
        offsets_at=offsets_at,
    )


def expected_argv(pristine_argv: bytes) -> bytes:
    """``compileExecArgv`` with our ``--preload`` flag appended."""
    if PRELOAD_FLAG in pristine_argv.split():
        return pristine_argv
    return (pristine_argv + b" " + PRELOAD_FLAG) if pristine_argv else PRELOAD_FLAG


def _validate_aot_header(data: bytes, aot_off: int, limit: int) -> None:
    """Assert the pristine ``BUNAOT01`` header matches our expected field layout.

    Refusing before touching disk turns a future shifted header into a clean
    refusal rather than an installed binary that crashes on startup.
    """
    if aot_off + AOT_HEADER_MIN > limit:
        raise BlobError("BUNAOT01 header is truncated before the module table")
    if data[aot_off : aot_off + len(AOT_MAGIC)] != AOT_MAGIC:
        raise BlobError("missing BUNAOT01 magic at AOT header offset")
    no_compile = data[aot_off + AOT_OFF_NO_COMPILE_FUNCTION_SOURCE]
    inspector = data[aot_off + AOT_OFF_COMPILE_INSPECTOR]
    if (
        no_compile != AOT_PRISTINE_NO_COMPILE_FUNCTION_SOURCE
        or inspector != AOT_PRISTINE_COMPILE_INSPECTOR
    ):
        raise BlobError(
            f"unexpected BUNAOT01 header bytes: "
            f"+{AOT_OFF_NO_COMPILE_FUNCTION_SOURCE:#x}={no_compile} "
            f"(expected {AOT_PRISTINE_NO_COMPILE_FUNCTION_SOURCE}), "
            f"+{AOT_OFF_COMPILE_INSPECTOR:#x}={inspector} "
            f"(expected {AOT_PRISTINE_COMPILE_INSPECTOR}); "
            "the AOT header layout may have shifted -- refusing to patch"
        )
    if _aot_string_table(memoryview(data)[aot_off:limit]) is None:
        impls_rel, impls_len = struct.unpack_from(
            "<II", data, aot_off + AOT_OFF_STRING_IMPLS
        )
        raise BlobError(
            f"BUNAOT01 string table header at +{AOT_OFF_STRING_IMPLS:#x} "
            f"(rel={impls_rel:#x}, len={impls_len:#x}) is invalid or out of bounds; "
            "the AOT header layout may have shifted -- refusing to patch"
        )


def append_preload(blob: Blob, source: bytes) -> bytes:
    """Return a blob with ``source`` embedded as :data:`PRELOAD_NAME` and wired
    into ``compileExecArgv``.

    Works identically on Bun AOT builds (``>= 2.1.339``) and pre-AOT JS+bytecode
    builds (``<= 2.1.337``): nothing pristine moves, no existing module record
    changes, no existing bytecode is dropped. On AOT builds the two header bytes
    that gate ``--preload`` are validated against their pristine values and
    flipped in place.
    """
    if blob.preload_module() is not None:
        raise BlobError("blob already carries a patch-cc preload module")

    out = bytearray(blob.data[: blob.table_off])
    aot_off = blob.aot_offset()
    if aot_off is not None:
        _validate_aot_header(blob.data, aot_off, blob.table_off)
        out[aot_off + AOT_OFF_NO_COMPILE_FUNCTION_SOURCE] = 0
        out[aot_off + AOT_OFF_COMPILE_INSPECTOR] = 1

    name_off = len(out)
    out += PRELOAD_NAME + b"\0"
    src_off = len(out)
    out += source + b"\0"
    new_argv = expected_argv(blob.payload(blob.argv_ptr))
    argv_off = len(out)
    out += new_argv + b"\0"

    # Keep the module table and tail at their original phase mod ALIGN.
    out += b"\0" * ((blob.table_off - len(out)) % ALIGN)
    new_table_off = len(out)
    out += blob.data[blob.table_off : blob.table_end]

    entry_base = blob.table_off + blob.entry_point_id * RECORD
    entry_flags = blob.data[entry_base + RECORD - 4 : entry_base + RECORD]
    record = (
        struct.pack(
            "<IIIIIIIIIIII",
            name_off,
            len(PRELOAD_NAME),
            src_off,
            len(source),
            0,
            0,  # sourcemap
            0,
            0,  # bytecode
            0,
            0,  # moduleInfo
            0,
            0,  # bytecodeOriginPath
        )
        + entry_flags
    )
    out += record
    new_table_len = blob.table_len + RECORD

    tail = blob.data[blob.table_end : blob.offsets_at]
    if blob.hashes_at is not None:
        hash_end = 4 * len(blob.modules)
        out += tail[:hash_end] + struct.pack("<I", 0) + tail[hash_end:]
    else:
        out += tail

    offsets_at = len(out)
    out += struct.pack(
        "<QIIIIII",
        offsets_at,
        new_table_off,
        new_table_len,
        blob.entry_point_id,
        argv_off,
        len(new_argv),
        blob.flags & ~FLAG_SOURCE_TEXT_CONTIGUOUS,
    )
    out += TRAILER
    return bytes(out)


def unwrap_section(section: bytes) -> bytes:
    """The blob behind the ``u64`` length prefix a container section carries."""
    if len(section) < 8:
        raise BlobError("unrecognised .bun section header")
    (size,) = struct.unpack_from("<Q", section, 0)
    if 8 + size > len(section):
        raise BlobError("the .bun section's size prefix runs past the section")
    return section[8 : 8 + size]


def wrap_section(blob: bytes) -> bytes:
    return struct.pack("<Q", len(blob)) + blob
