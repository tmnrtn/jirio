"""Create issues in a Jira project from a jirio JSON or CSV export.

Only fields that mean the same thing on any Jira site are carried over:
summary, issue type, description, priority, labels, components and due date.
Status, assignee, reporter and dates are not settable on create (or refer to
accounts that may not exist on the target site), so they are ignored.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adf import is_adf, text_to_adf
from .client import BULK_CREATE_LIMIT, JiraClient

IMPORTABLE_FIELDS = ["issuetype", "description", "priority", "labels", "components", "duedate"]
DEFAULT_ISSUE_TYPE = "Task"


@dataclass
class ImportRow:
    source_key: str
    summary: str
    issuetype: str = ""
    description: dict | None = None
    priority: str = ""
    labels: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    duedate: str = ""
    # every source value as found: JSON fields by id, or CSV cells by header
    values: dict = field(default_factory=dict)


@dataclass
class ImportResult:
    row: ImportRow
    created_key: str = ""
    error: str = ""


def _name(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("value") or "")
    return str(value or "").strip()


def _names(value: Any) -> list[str]:
    if isinstance(value, list):
        return [n for n in (_name(v) for v in value) if n]
    if isinstance(value, str):
        return [part.strip() for part in value.split(";") if part.strip()]
    return []


def _description(value: Any) -> dict | None:
    if is_adf(value):
        return value
    if isinstance(value, str):
        return text_to_adf(value)
    return None


def row_from_fields(source_key: str, fields: dict) -> ImportRow:
    return ImportRow(
        source_key=source_key,
        summary=str(fields.get("summary") or "").strip(),
        issuetype=_name(fields.get("issuetype")),
        description=_description(fields.get("description")),
        priority=_name(fields.get("priority")),
        labels=_names(fields.get("labels")),
        components=_names(fields.get("components")),
        duedate=str(fields.get("duedate") or "").strip(),
    )


def load_rows(path: Path) -> list[ImportRow]:
    path = Path(path)
    if path.suffix.lower() == ".json":
        doc = json.loads(path.read_text(encoding="utf-8"))
        issues = doc["issues"] if isinstance(doc, dict) else doc
        raw = [(i.get("key", ""), i.get("fields", {})) for i in issues]
        return [_with_values(row_from_fields(key, f), f) for key, f in raw]
    with open(path, newline="", encoding="utf-8-sig") as f:
        cells = [{h: v for h, v in r.items() if h is not None} for r in csv.DictReader(f)]
    rows = []
    for row in cells:
        loose = _normalise_headers(row)
        values = {h: v for h, v in row.items() if h.strip().lower() != "key"}
        rows.append(_with_values(row_from_fields(loose.get("key", ""), loose), values))
    return rows


def _with_values(row: ImportRow, values: dict) -> ImportRow:
    row.values = dict(values)
    return row


def columns_in(rows: list[ImportRow]) -> list[str]:
    """Every column (CSV header or JSON field id) in the file, in first-seen order."""
    return list(dict.fromkeys(h for row in rows for h in row.values))


def _normalise_headers(row: dict) -> dict:
    """Match CSV headers loosely ("Issue Type", "Due date", "Description") so
    columns labelled by display name import as well as ones named by id.
    The first column wins if two normalise to the same name."""
    out: dict = {}
    for header, value in row.items():
        if header is not None:
            out.setdefault(header.replace(" ", "").lower(), value)
    return out


def build_fields(
    row: ImportRow, project_key: str, carry: Iterable[str], extra_labels: Iterable[str] = ()
) -> dict:
    """The create-issue `fields` payload for one row."""
    carry = set(carry)
    fields: dict[str, Any] = {
        "project": {"key": project_key},
        "summary": row.summary,
        "issuetype": {
            "name": (row.issuetype if "issuetype" in carry else "") or DEFAULT_ISSUE_TYPE
        },
    }
    if "description" in carry and row.description:
        fields["description"] = row.description
    if "priority" in carry and row.priority:
        fields["priority"] = {"name": row.priority}
    # Jira labels can't contain spaces
    labels = [label.replace(" ", "_") for label in row.labels] if "labels" in carry else []
    labels += [label.replace(" ", "_") for label in extra_labels if label.strip()]
    if labels:
        fields["labels"] = list(dict.fromkeys(labels))
    if "components" in carry and row.components:
        fields["components"] = [{"name": c} for c in row.components]
    if "duedate" in carry and row.duedate:
        fields["duedate"] = row.duedate[:10]
    return fields


def _error_text(error: dict) -> str:
    detail = error.get("elementErrors", {})
    parts = list(detail.get("errorMessages") or [])
    parts += [f"{k}: {v}" for k, v in (detail.get("errors") or {}).items()]
    return "; ".join(parts) or "unknown error"


def import_rows(
    client: JiraClient,
    rows: list[ImportRow],
    project_key: str,
    carry: Iterable[str],
    extra_labels: Iterable[str] = (),
    progress: Callable[[int, int], None] | None = None,
) -> list[ImportResult]:
    carry = list(carry)
    results = [ImportResult(row) for row in rows]
    for start in range(0, len(rows), BULK_CREATE_LIMIT):
        batch = list(range(start, min(start + BULK_CREATE_LIMIT, len(rows))))
        todo = []
        for i in batch:
            if rows[i].summary:
                todo.append(i)
            else:
                results[i].error = "no summary"
        if todo:
            payloads = [build_fields(rows[i], project_key, carry, extra_labels) for i in todo]
            created, errors = client.bulk_create(payloads)
            failed = {e["failedElementNumber"]: _error_text(e) for e in errors}
            # Jira lists created issues in request order, skipping failures
            created_iter = iter(created)
            for n, i in enumerate(todo):
                if n in failed:
                    results[i].error = failed[n]
                else:
                    issue = next(created_iter, None)
                    results[i].created_key = issue["key"] if issue else ""
                    if not issue:
                        results[i].error = "not reported by Jira"
        if progress:
            progress(batch[-1] + 1, len(rows))
    return results
