"""One API over the two binary containers we support: ELF and Mach-O."""

from __future__ import annotations

import os
import shutil
import signal
import struct
import subprocess
from dataclasses import dataclass

from . import blob as blobmod
from . import elf, macho
from .errors import BunError

#: Env sentinel checked by ``/$bunfs/root/__patch_cc.js`` on startup so
#: :func:`boot_verify` can prove preload execution even when ``version-marker``
#: is off.
BOOT_CHECK_ENV = "PATCH_CC_BOOT_CHECK"
BOOT_CHECK_SENTINEL = "__PATCH_CC_PRELOAD_OK__"

ELF_MAGIC = b"\x7fELF"
MACHO_MAGICS = {
    b"\xcf\xfa\xed\xfe",
    b"\xce\xfa\xed\xfe",  # thin, LE
    b"\xfe\xed\xfa\xcf",
    b"\xfe\xed\xfa\xce",  # thin, BE
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",  # fat
}


class ContainerError(BunError):
    pass


def detect(path: str) -> str:
    with open(path, "rb") as handle:
        magic = handle.read(4)
    if magic == ELF_MAGIC:
        return "elf"
    if magic in MACHO_MAGICS:
        return "macho"
    raise ContainerError(
        f"{path} is neither ELF nor Mach-O. Claude Code must be the native "
        "build -- reinstall with `curl -fsSL https://claude.ai/install.sh | bash`."
    )


@dataclass(slots=True)
class Bundle:
    """The parsed Bun blob plus container metadata needed to put it back."""

    path: str
    kind: str
    blob: blobmod.Blob
    binary_size: int

    @property
    def is_aot(self) -> bool:
        return self.blob.is_aot

    @property
    def preload(self) -> bytes | None:
        return self.blob.preload_source()


def read(path: str) -> Bundle:
    kind = detect(path)
    if kind == "elf":
        with open(path, "rb") as handle:
            raw = handle.read()
        section = elf.read_section(raw)
    else:
        section = macho.read_section(path)

    parsed = blobmod.parse(blobmod.unwrap_section(section))
    return Bundle(
        path=path,
        kind=kind,
        blob=parsed,
        binary_size=os.path.getsize(path),
    )


def write(
    bundle: Bundle,
    preload_source: bytes,
    out_path: str,
    *,
    boot_check: bool = True,
) -> None:
    """Embed ``preload_source`` into a copy of ``bundle`` at ``out_path``.

    Staged to a temp file, re-extracted, verified byte-exact against the
    pristine blob, and (when ``boot_check`` is true) boot-tested with
    ``--version`` before replacing ``out_path``.
    """
    section = blobmod.wrap_section(blobmod.append_preload(bundle.blob, preload_source))
    tmp = f"{out_path}.patch-cc.tmp"

    try:
        if bundle.kind == "elf":
            with open(bundle.path, "rb") as handle:
                raw = handle.read()
            patched_bytes = elf.write_section(raw, section)
            with open(tmp, "wb") as handle:
                handle.write(patched_bytes)
            os.chmod(tmp, os.stat(bundle.path).st_mode & 0o7777)
        else:
            shutil.copy2(bundle.path, tmp)
            macho.write_section(tmp, section)

        verify(tmp, preload_source, pristine=bundle.blob)
        if boot_check:
            boot_verify(tmp)
        os.replace(tmp, out_path)
    except BaseException:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise


def boot_verify(path: str, *, timeout: float = 60.0) -> str:
    """Execute ``<path> --version`` and assert the binary boots and runs our preload."""
    env = {**os.environ, BOOT_CHECK_ENV: "1"}
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ContainerError(
            f"staged binary hung: --version did not return in {timeout:.0f}s"
        ) from exc
    except OSError as exc:
        raise ContainerError(f"staged binary could not be executed: {exc}") from exc
    if proc.returncode != 0:
        reason = f"exit {proc.returncode}"
        if proc.returncode < 0:
            try:
                reason = f"signal {signal.Signals(-proc.returncode).name}"
            except ValueError:
                reason = f"signal {-proc.returncode}"
        noise = (proc.stderr or proc.stdout).strip().splitlines()
        cause = next(
            (line for line in noise if "panic" in line),
            noise[-1] if noise else "",
        )
        detail = f": {cause.strip()}" if cause else ""
        raise ContainerError(f"staged binary died on --version ({reason}){detail}")
    if BOOT_CHECK_SENTINEL not in proc.stderr:
        raise ContainerError(
            "staged binary ran --version but the embedded preload did not execute"
        )
    return proc.stdout


def verify(path: str, expected_preload: bytes, *, pristine: blobmod.Blob) -> None:
    """Re-extract from a written binary and assert it is the pristine blob plus
    the exact embedded preload module (and, on AOT, the 2 preload-unlock bytes).
    """
    try:
        written = read(path)
    except Exception as exc:
        raise ContainerError(f"patched binary could not be re-read: {exc}") from exc

    out = written.blob
    if out.preload_source() != expected_preload:
        raise ContainerError(
            "patched binary did not round-trip: embedded preload differs from what we wrote"
        )

    expected_arena = bytearray(pristine.data[: pristine.table_off])
    aot_off = pristine.aot_offset()
    if aot_off is not None:
        expected_arena[aot_off + blobmod.AOT_OFF_NO_COMPILE_FUNCTION_SOURCE] = 0
        expected_arena[aot_off + blobmod.AOT_OFF_COMPILE_INSPECTOR] = 1
    if out.data[: pristine.table_off] != bytes(expected_arena):
        raise ContainerError("patched binary moved or changed a pristine arena byte")

    if len(out.modules) != len(pristine.modules) + 1:
        raise ContainerError(
            f"patched binary has {len(out.modules)} modules; expected "
            f"{len(pristine.modules) + 1}"
        )
    if (
        out.data[out.table_off : out.table_off + pristine.table_len]
        != pristine.data[pristine.table_off : pristine.table_end]
    ):
        raise ContainerError("patched binary altered an existing module table record")

    added = out.modules[-1]
    if added.name[0] < pristine.table_off or added.contents[0] < pristine.table_off:
        raise ContainerError(
            "embedded preload module is not placed in the bytes appended after the arena"
        )
    if added.bytecode != (0, 0):
        raise ContainerError("embedded preload module unexpectedly carries bytecode")

    pristine_tail = pristine.data[pristine.table_end : pristine.offsets_at]
    if pristine.hashes_at is not None:
        hash_end = 4 * len(pristine.modules)
        expected_tail = (
            pristine_tail[:hash_end] + struct.pack("<I", 0) + pristine_tail[hash_end:]
        )
    else:
        expected_tail = pristine_tail
    if out.data[out.table_end : out.offsets_at] != expected_tail:
        raise ContainerError(
            "patched binary's tail changed beyond the appended preload's hash word"
        )

    if out.flags != pristine.flags & ~blobmod.FLAG_SOURCE_TEXT_CONTIGUOUS:
        raise ContainerError(
            f"patched binary carries flags {out.flags:#x} where the pristine "
            f"blob's {pristine.flags:#x} less the contiguity bit was meant"
        )
    if out.entry_point_id != pristine.entry_point_id:
        raise ContainerError("patched binary names a different entry module")
    want_argv = blobmod.expected_argv(pristine.payload(pristine.argv_ptr))
    if out.payload(out.argv_ptr) != want_argv:
        raise ContainerError("patched binary's compileExecArgv did not round-trip")
