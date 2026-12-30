"""Mach-O Bun payload handling for macOS, via LIEF.

The blob starts at ``__BUN``'s first section and runs for its ``u64`` size
prefix across contiguous ``__BUN*`` sections (in file offset and virtual
address): one ``__BUN,__bun`` section on older builds, or ``__BUN``,
``__BUN_CODE``, and ``__BUN_DATA`` on split AOT builds. Both layouts follow
the same span rule, and only the tail segment grows (via LIEF, which shifts
``__LINKEDIT`` and updates every load command referencing it).

Any edit invalidates the code signature, and on Apple Silicon an unsigned or
stale-signature binary is killed on launch, so the signature is removed before
writing and an ad-hoc one is applied after.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
from dataclasses import dataclass
from typing import Any

from .errors import BunError

SEGMENT = "__BUN"
LINKEDIT = "__LINKEDIT"


class MachOError(BunError):
    """The Mach-O could not be read or rewritten."""


@dataclass(slots=True)
class _Span:
    start: int
    length: int
    tail_segment: Any
    tail_section: Any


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
    if hasattr(fat, "at"):
        if len(fat) != 1:
            raise MachOError(
                f"universal Mach-O binary ({len(fat)} slices) is not supported: {path}"
            )
        binary = fat.at(0)
    else:
        binary = fat
    if binary is None:
        raise MachOError(f"no Mach-O slice found in {path}")
    return lief, binary


def _is_bun_segment(name: str) -> bool:
    return name == SEGMENT or name.startswith(f"{SEGMENT}_")


def _head_section(binary):
    head = binary.get_segment(SEGMENT)
    if head is None:
        raise MachOError(f"no {SEGMENT} segment -- not a Bun standalone binary")
    sections = [s for s in head.sections if int(s.size) > 0]
    if not sections:
        raise MachOError(f"{SEGMENT} segment has no payload sections")
    return min(sections, key=lambda s: int(s.offset))


def _span(path: str, binary) -> _Span:
    first = _head_section(binary)
    start = int(first.offset)
    with open(path, "rb") as handle:
        handle.seek(start)
        prefix = handle.read(8)
    if len(prefix) < 8:
        raise MachOError(f"{SEGMENT} section is truncated")
    length = 8 + struct.unpack("<Q", prefix)[0]

    owned = sorted(
        (
            (int(section.offset), segment, section)
            for segment in binary.segments
            if _is_bun_segment(segment.name)
            for section in segment.sections
            if int(section.size) > 0 and int(section.offset) >= start
        ),
        key=lambda item: item[0],
    )
    file_cursor = start
    vm_cursor = int(first.virtual_address)
    for offset, segment, section in owned:
        size = int(section.size)
        if offset != file_cursor or int(section.virtual_address) != vm_cursor:
            break
        file_cursor += size
        vm_cursor += size
        if start + length <= file_cursor:
            return _Span(start, length, segment, section)
    raise MachOError(
        "the Bun payload's size prefix runs past its contiguous __BUN sections"
    )


def _check_growth_is_safe(binary, span: _Span, payload_len: int) -> None:
    if payload_len < span.length:
        raise MachOError("cannot shrink the Bun payload in place")
    segment = span.tail_segment
    section = span.tail_section
    sec_off = int(section.offset)
    sec_end = sec_off + int(section.size)
    seg_off = int(segment.file_offset)
    seg_file_end = seg_off + int(segment.file_size)
    seg_vm_end = int(segment.virtual_address) + int(segment.virtual_size)
    if sec_off < seg_off or sec_end > seg_file_end:
        raise MachOError(f"{segment.name},{section.name} lies outside its segment")
    if any(
        int(other.size) > 0 and int(other.offset) >= sec_end
        for other in segment.sections
    ):
        raise MachOError(
            f"cannot grow {segment.name},{section.name}: another section follows it"
        )
    following = [
        seg.name
        for seg in binary.segments
        if seg.name != LINKEDIT
        and (seg.name, int(seg.file_offset)) != (segment.name, seg_off)
        and (
            (
                int(seg.file_size) > 0
                and int(seg.file_offset) + int(seg.file_size) > seg_file_end
            )
            or (
                int(seg.virtual_size) > 0
                and int(seg.virtual_address) + int(seg.virtual_size) > seg_vm_end
            )
        )
    ]
    if following:
        raise MachOError(
            f"cannot extend {segment.name}: segments other than {LINKEDIT} follow it: "
            + ", ".join(following)
        )


def read_section(path: str) -> bytes:
    _lief_mod, binary = _binary(path)
    span = _span(path, binary)
    with open(path, "rb") as handle:
        handle.seek(span.start)
        data = handle.read(span.length)
    if len(data) < span.length:
        raise MachOError(f"{SEGMENT} payload is truncated")
    return data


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
    span = _span(path, binary)
    _check_growth_is_safe(binary, span, len(payload))

    if binary.has_code_signature:
        binary.remove_signature()

    segment = span.tail_segment
    section = span.tail_section
    orig_tail_off = int(section.offset)
    new_end = span.start + len(payload)
    seg_capacity = int(segment.file_offset) + min(
        int(segment.file_size), int(segment.virtual_size)
    )
    deficit = new_end - seg_capacity
    if deficit > 0:
        page = _page_size(lief, binary)
        aligned = -(-deficit // page) * page
        if not binary.extend_segment(segment, aligned):
            raise MachOError(f"failed to extend {segment.name} by {aligned} bytes")

    if int(_head_section(binary).offset) != span.start or (
        int(section.offset) != orig_tail_off
    ):
        raise MachOError(f"extending {segment.name} relocated {SEGMENT} sections")

    section.size = new_end - orig_tail_off
    binary.write(out_path)

    with open(out_path, "r+b") as handle:
        handle.seek(span.start)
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
