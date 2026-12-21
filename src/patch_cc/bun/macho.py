"""Mach-O Bun payload handling for macOS, via LIEF.

The blob starts at the section of the ``__BUN`` segment (``__bun`` on older
builds, ``__bun_data`` from 2.1.353) and runs for its ``u64`` size prefix. Those
builds split it across back-to-back ``__BUN``, ``__BUN_CODE`` and ``__BUN_DATA``
segments, contiguous in the file and in memory, so the blob is read straight
from the file and only the segment holding its end grows. The single-section
layout is the same rule with one segment.

Unlike ELF, we use LIEF to grow the segment. Mach-O segment growth means
shifting ``__LINKEDIT`` and fixing every load command that references it --
LIEF does that correctly, and growth is page-aligned and bounded.

Any edit invalidates the code signature, and on Apple Silicon an unsigned or
stale-signature binary is killed on launch rather than merely warned about. So
the signature is removed before writing and an ad-hoc one is applied after.
"""

from __future__ import annotations

import shutil
import struct
import subprocess

from .errors import BunError

SEGMENT = "__BUN"


class MachOError(BunError):
    """The Mach-O could not be read or rewritten."""


def _lief():
    try:
        import lief
    except ImportError as exc:  # pragma: no cover - platform dependent
        raise MachOError(
            "LIEF is required to patch macOS binaries. Install it with "
            "`uv tool install patch-cc` or `pip install lief`."
        ) from exc
    lief.logging.disable()
    return lief


def _binary(path: str):
    lief = _lief()
    fat = lief.MachO.parse(path)
    if fat is None:
        raise MachOError(f"not a Mach-O binary: {path}")
    # `parse` returns a FatBinary; Claude ships thin per-arch binaries.
    binary = fat.at(0) if hasattr(fat, "at") else fat
    if binary is None:
        raise MachOError(f"no Mach-O slice found in {path}")
    return lief, binary


def _span(path: str, binary):
    """``(start, length, tail_segment, tail_section)`` of the size-prefixed blob."""
    head = binary.get_segment(SEGMENT)
    if head is None or not head.sections:
        raise MachOError(f"no {SEGMENT} segment -- not a Bun standalone binary")
    start = int(head.sections[0].offset)
    with open(path, "rb") as handle:
        handle.seek(start)
        prefix = handle.read(8)
    if len(prefix) < 8:
        raise MachOError(f"{SEGMENT} section is truncated")
    length = 8 + struct.unpack("<Q", prefix)[0]

    # Every byte of the blob must sit in __BUN* sections laid end to end.
    owned = sorted(
        (
            (int(section.offset), segment, section)
            for segment in binary.segments
            if segment.name.startswith(SEGMENT)
            for section in segment.sections
            if section.offset >= start
        ),
        key=lambda item: item[0],
    )
    cursor = start
    for offset, segment, section in owned:
        if offset != cursor:
            break
        cursor += int(section.size)
        if start + length <= cursor:
            return start, length, segment, section
    raise MachOError("the Bun payload's size prefix runs past its __BUN sections")


def read_section(path: str) -> bytes:
    _lief_mod, binary = _binary(path)
    start, length, _segment, _section = _span(path, binary)
    with open(path, "rb") as handle:
        handle.seek(start)
        return handle.read(length)


def _page_size(lief, binary) -> int:
    try:
        return (
            16384
            if binary.header.cpu_type == lief.MachO.Header.CPU_TYPE.ARM64
            else 4096
        )
    except AttributeError:  # pragma: no cover - LIEF API drift
        return 16384


def write_section(path: str, payload: bytes, out_path: str | None = None) -> None:
    """Replace the size-prefixed Bun payload with ``payload`` and re-sign ad-hoc."""
    out_path = out_path or path
    lief, binary = _binary(path)
    start, length, segment, section = _span(path, binary)

    if binary.has_code_signature:
        binary.remove_signature()

    # The rewrite only ever grows the blob (docs/INTERNALS.md): the edited
    # modules' text is appended and nothing pristine moves, so only the tail
    # segment grows and every earlier byte keeps its file offset and address.
    grow = len(payload) - length
    if grow > 0:
        page = _page_size(lief, binary)
        aligned = -(-grow // page) * page
        if not binary.extend_segment(segment, aligned):
            raise MachOError(f"failed to extend {segment.name} by {aligned} bytes")
    section.size = start + len(payload) - int(section.offset)
    binary.write(out_path)

    with open(out_path, "r+b") as handle:
        handle.seek(start)
        handle.write(payload)
    codesign(out_path)


def codesign(path: str) -> None:
    """Apply an ad-hoc signature. Required for the binary to run on arm64."""
    if not shutil.which("codesign"):  # pragma: no cover - macOS only
        raise MachOError("`codesign` not found; cannot sign the patched binary")
    result = subprocess.run(
        ["codesign", "--sign", "-", "--force", path],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:  # pragma: no cover - macOS only
        raise MachOError(f"codesign failed: {result.stderr.strip()}")
