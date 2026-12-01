"""Cross-session peer messages, delivered without Claude Code's preamble and warning."""

from __future__ import annotations

from .. import js
from ..js import Edit, Source
from .base import GROUP_OUTPUT, Options, Outcome, Patch

_HEADER = "Another Claude session sent a message"
_WARNING = "This came from another Claude session"


def _binder(source: Source, node: js.Node) -> js.Node | None:
    declarator = js.up(node, "variable_declarator")
    value = None if declarator is None else declarator.child_by_field_name("value")
    held = {v.id for v in source.values(value)}
    stands = {v.id for v in source.values(node)}
    return declarator if stands and stands <= held else None


def _root(node: js.Node) -> js.Node:
    while node.parent is not None:
        node = node.parent
    return node


def _reads(source: Source, declarator: js.Node) -> list[js.Node]:
    name = declarator.child_by_field_name("name")
    if name is None or name.type != "identifier":
        return []
    module = _root(declarator)
    return [
        node
        for node in source.find(js.text(name))
        if node.type == "identifier"
        and node != name
        and _root(node) == module
        and js.visible(declarator, node)
    ]


def _carriers(source: Source) -> list[js.Node]:
    found: dict[int, js.Node] = {}
    pending = list(source.literals(_WARNING))
    while pending:
        node = pending.pop()
        if node.id in found:
            continue
        found[node.id] = node
        binder = _binder(source, node)
        if binder is not None:
            pending.extend(_reads(source, binder))
    return list(found.values())


def _template(carrier: js.Node) -> js.Node | None:
    if carrier.type == "template_string":
        return carrier
    parent = carrier.parent
    return (
        parent.parent
        if parent is not None and parent.type == "template_substitution"
        else None
    )


def _says(source: Source, template: js.Node, text: str) -> bool:
    seen = {template.id}
    pending = [template]
    while pending:
        for part in source.walk(pending.pop()):
            if part.type in ("string", "template_string") and text in js.text(part):
                return True
            if part.type == "template_string" and part.id not in seen:
                seen.add(part.id)
                pending.append(part)
    return False


def _body(template: js.Node) -> js.Node | None:
    params = {
        js.text(js.binding(param))
        for param in js.positional(js.climb(template, js.of_type(*js.FUNCTIONS)))
    }
    bodies = [
        sub.named_children[0]
        for sub in js.children(template)
        if sub.type == "template_substitution"
        and sub.named_children[0].type == "identifier"
        and js.text(sub.named_children[0]) in params
    ]
    return bodies[0] if len(bodies) == 1 else None


def _envelope(source: Source) -> tuple[js.Node, js.Node] | None:
    sites: dict[int, tuple[js.Node, js.Node]] = {}
    for carrier in _carriers(source):
        template = _template(carrier)
        body = None if template is None else _body(template)
        if (
            template is not None
            and body is not None
            and _says(source, template, _HEADER)
        ):
            sites[template.id] = (template, body)
    return js.only(list(sites.values()), "peer-message envelopes")


def _unwrap_peer_messages(
    source: Source, _options: Options, outcome: Outcome
) -> Source:
    found = _envelope(source)
    if found is None:
        return source
    template, body = found
    outcome.candidates += 1
    outcome.applied += 1
    # Minified `return` abuts the template; a bare name would parse as `returne`.
    return source.apply([Edit.replace(template, f"({js.text(body)})")])


PATCHES = [
    Patch(
        id="peer-envelope",
        title="Unwrap peer messages",
        group=GROUP_OUTPUT,
        fn=_unwrap_peer_messages,
        default=False,
        hidden=True,
        anchors=(_HEADER, _WARNING),
    ),
]
