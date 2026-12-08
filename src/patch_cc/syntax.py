"""Tree-sitter JavaScript syntax gate for generated preload and plugin code.

Every byte of JavaScript patch-cc writes into a Claude binary (or its embedded
UI plugin) is parsed from scratch here before the binary is touched.
"""

from __future__ import annotations

from dataclasses import dataclass

_CONTEXT = 90


class SyntaxGateError(RuntimeError):
    """Generated JavaScript did not parse cleanly. Nothing has been written."""


@dataclass(frozen=True, slots=True)
class Defect:
    offset: int
    kind: str
    missing: bool
    context: str

    def __str__(self) -> str:
        what = f"missing {self.kind}" if self.missing else self.kind
        return f"{what} at byte {self.offset:,}\n    ...{self.context}..."


def _parser():
    try:
        import tree_sitter_javascript
        from tree_sitter import Language, Parser
    except ImportError as exc:  # pragma: no cover - install-shape problem
        raise SyntaxGateError(
            "the JavaScript parser is unavailable, so generated code cannot be "
            f"checked before writing; reinstall patch-cc with its dependencies ({exc})"
        ) from exc
    return Parser(Language(tree_sitter_javascript.language()))


def _first_error(node):
    if node.type == "ERROR" or node.is_missing:
        return node
    for child in node.children:
        if child.has_error:
            found = _first_error(child)
            if found is not None:
                return found
    return None


def check(source: bytes) -> Defect | None:
    """Return the first syntax defect in ``source``, or ``None`` if it parses."""
    tree = _parser().parse(source)
    if not tree.root_node.has_error:
        return None
    bad = _first_error(tree.root_node)
    if bad is None:
        return None
    at = bad.start_byte
    window = source[max(0, at - _CONTEXT) : at + _CONTEXT]
    return Defect(
        offset=at,
        kind=bad.type,
        missing=bad.is_missing,
        context=window.decode("utf8", "replace"),
    )


def verify(source: bytes, label: str = "preload") -> None:
    """Raise :class:`SyntaxGateError` if ``source`` has any syntax defect."""
    defect = check(source)
    if defect is not None:
        raise SyntaxGateError(f"generated {label} JS does not parse: {defect}")
