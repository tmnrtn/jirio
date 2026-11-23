"""Parse the export field list into what Jira is asked for and the CSV columns.

Entry forms (comma-separated):

    summary                       a field, by id or display name ("Story Points")
    parent.summary                a path into a linked entity
    Epic Type=parent.issuetype.name   the same, with an explicit column label
    *all / *navigable / -summary  Jira's own syntax, passed through untouched

Jira has no dot syntax: it returns whole linked objects. So only the root of a
path is requested, and the rest is applied to the response.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Column:
    label: str  # CSV header
    root: str  # field id requested from Jira
    path: tuple[str, ...] = ()


@dataclass
class FieldPlan:
    request: list[str]  # what Jira is asked for: field ids and passthroughs
    columns: list[Column]
    skipped: list[str]  # entries dropped, with the reason
    wildcard: bool = False  # *all or *navigable: CSV adds a column per returned field


def split_entry(entry: str) -> tuple[str | None, str]:
    """'Label=path' -> ('Label', 'path'); 'path' -> (None, 'path')."""
    label, eq, token = entry.partition("=")
    if eq and label.strip():
        return label.strip(), token.strip()
    return None, entry.strip()


def is_passthrough(token: str) -> bool:
    return token.startswith(("*", "-"))


def resolve_root(name: str, known: list[dict]) -> tuple[str | None, str]:
    """A field's id from its id, key or display name (any case). An id or key
    match wins; a display name must be unique. Returns (id, '') or (None, why)."""
    lowered = name.lower()
    for field in known:
        if lowered in ((field.get("id") or "").lower(), (field.get("key") or "").lower()):
            return field["id"], ""
    matches = [f["id"] for f in known if (f.get("name") or "").lower() == lowered]
    if len(matches) == 1:
        return matches[0], ""
    if matches:
        return None, f"ambiguous, use one of {', '.join(matches)}"
    return None, "not on this Jira site"


def plan_fields(entries: list[str], known: list[dict]) -> FieldPlan:
    plan = FieldPlan(request=[], columns=[], skipped=[])

    def request(field_id: str) -> None:
        if field_id not in plan.request:
            plan.request.append(field_id)

    for entry in entries:
        label, token = split_entry(entry)
        if not token:
            continue
        if is_passthrough(token):
            request(token)
            plan.wildcard |= token in ("*all", "*navigable")
            continue
        root, *path = [s.strip() for s in token.split(".") if s.strip()]
        field_id, why = resolve_root(root, known)
        if not field_id:
            plan.skipped.append(f"{entry} ({why})")
            continue
        request(field_id)
        plan.columns.append(Column(label or token, field_id, tuple(path)))
    return plan


def select(value: Any, path: tuple[str, ...]) -> Any:
    """Walk a path through a field value. Linked issues nest their data under
    'fields', so parent.summary works without spelling out parent.fields.summary;
    lists map elementwise, so fixVersions.name gives every version's name."""
    if value is None or not path:
        return value
    if isinstance(value, list):
        return [v for v in (select(item, path) for item in value) if v not in (None, "", [])]
    if not isinstance(value, dict):
        return None
    head, rest = path[0], path[1:]
    nxt = value.get(head)
    if nxt is None and isinstance(value.get("fields"), dict):
        nxt = value["fields"].get(head)
    return select(nxt, rest)
