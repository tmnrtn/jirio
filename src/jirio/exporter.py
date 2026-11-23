"""Export issues matching a JQL query to JSON (lossless) or CSV (flattened)."""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adf import adf_to_text, is_adf
from .client import JiraClient

DEFAULT_FIELDS = [
    "summary",
    "issuetype",
    "status",
    "priority",
    "assignee",
    "reporter",
    "labels",
    "components",
    "parent",
    "duedate",
    "created",
    "updated",
    "description",
]

LIST_SEPARATOR = "; "

Progress = Callable[[int], None]


def resolve_fields(requested: Iterable[str], known: list[dict]) -> list[str]:
    """Map each requested field (id, key or display name, any case) to its id.
    An id or key match beats a name match, since names needn't be unique.
    Unknown names are kept as given so Jira can report them."""
    lookup: dict[str, str] = {}
    for attrs in (("id", "key"), ("name",)):
        for field in known:
            for attr in attrs:
                if field.get(attr):
                    lookup.setdefault(field[attr].lower(), field["id"])
    resolved = []
    for name in requested:
        name = name.strip()
        if name:
            field_id = lookup.get(name.lower(), name)
            if field_id not in resolved:
                resolved.append(field_id)
    return resolved


def field_token(field: dict, known: list[dict]) -> str:
    """How to write a field in the Fields box: system fields by id (already
    readable: summary, status), custom fields by name when that name is
    unambiguous (Story Points rather than customfield_10016), else by id."""
    if not field.get("custom"):
        return field["id"]
    name = (field.get("name") or "").strip()
    lowered = name.lower()
    clashes = sum(1 for f in known if (f.get("name") or "").strip().lower() == lowered)
    taken = any(
        lowered in ((f.get("id") or "").lower(), (f.get("key") or "").lower()) for f in known
    )
    if name and "," not in name and clashes == 1 and not taken:
        return name
    return field["id"]


def fetch_issues(
    client: JiraClient, jql: str, fields: list[str], progress: Progress | None = None
) -> list[dict]:
    issues = []
    for issue in client.search(jql, fields):
        issues.append({"key": issue["key"], "fields": issue.get("fields", {})})
        if progress:
            progress(len(issues))
    return issues


def write_json(path: Path, issues: list[dict], *, site: str, jql: str, fields: list[str]) -> None:
    doc = {
        "jirio": 1,
        "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "site": site,
        "jql": jql,
        "fields": fields,
        "issues": issues,
    }
    Path(path).write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")


def flatten(value: Any) -> str:
    """Render one field value as a CSV cell."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    if isinstance(value, list):
        return LIST_SEPARATOR.join(s for s in (flatten(v) for v in value) if s)
    if is_adf(value):
        return adf_to_text(value)
    if isinstance(value, dict):
        # parent/linked issues carry a key; users a displayName; most named
        # entities (status, priority, type, component, version) a name;
        # select-list custom fields a value.
        for attr in ("key", "displayName", "name", "value"):
            if attr in value:
                return str(value[attr])
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def write_csv(path: Path, issues: list[dict], fields: list[str]) -> None:
    # utf-8-sig so Excel detects the encoding when the file is double-clicked
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["key", *fields])
        for issue in issues:
            row = [issue["key"]]
            row += [flatten(issue["fields"].get(name)) for name in fields]
            writer.writerow(row)
