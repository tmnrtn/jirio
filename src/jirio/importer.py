"""Create issues in a Jira project from a jirio JSON or CSV export.

Two kinds of field are carried over:

- the *Copy fields*, which mean the same thing on any Jira site: summary, issue
  type, description, priority, labels, components and due date;
- *other fields*: any other column that names a field on the target site's
  create screen for the issue's type, such as parent, fix versions, story
  points or rich-text custom fields. Values are converted exactly as an update
  would convert them, so a JSON export keeps its rich text.

Status can't be set on create, and assignee, reporter and dates refer to the
source site, so those columns are left unticked by default.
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
from .fieldspec import resolve_root

IMPORTABLE_FIELDS = ["issuetype", "description", "priority", "labels", "components", "duedate"]
DEFAULT_ISSUE_TYPE = "Task"

# Set by build_fields itself, so never taken from "other fields"
CORE_FIELDS = {"key", "project", "summary", *IMPORTABLE_FIELDS}

# Other columns left unticked unless chosen: set by Jira, not settable on
# create, or tied to the source site's accounts
UNTICKED_BY_DEFAULT = {
    "status",
    "statuscategorychangedate",
    "created",
    "updated",
    "resolution",
    "resolutiondate",
    "lastviewed",
    "creator",
    "reporter",
    "assignee",
    "watches",
    "votes",
    "comment",
    "worklog",
    "attachment",
    "issuelinks",
    "subtasks",
    "progress",
    "aggregateprogress",
    "timetracking",
}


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
    notes: list[str] = field(default_factory=list)  # other fields not applied, with why

    def describe(self) -> str:
        text = self.created_key or f"failed: {self.error}"
        if self.notes:
            text += "; not applied: " + "; ".join(self.notes)
        return text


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
        raw = [(i.get("key") or "", i.get("fields", {})) for i in issues]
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


def _loose(header: str) -> str:
    return header.replace(" ", "").lower()


def other_columns(rows: list[ImportRow]) -> list[str]:
    """Columns that aren't summary, key or a Copy field: candidates for
    'other fields' on create."""
    return [h for h in columns_in(rows) if _loose(h) not in CORE_FIELDS]


def ticked_by_default(header: str) -> bool:
    return _loose(header) not in UNTICKED_BY_DEFAULT


def _normalise_headers(row: dict) -> dict:
    """Match CSV headers loosely ("Issue Type", "Due date", "Description") so
    columns labelled by display name import as well as ones named by id.
    The first column wins if two normalise to the same name."""
    out: dict = {}
    for header, value in row.items():
        if header is not None:
            out.setdefault(_loose(header), value)
    return out


def issue_type_of(row: ImportRow, carry: Iterable[str]) -> str:
    return (row.issuetype if "issuetype" in set(carry) else "") or DEFAULT_ISSUE_TYPE


def build_fields(
    row: ImportRow,
    project_key: str,
    carry: Iterable[str],
    extra_labels: Iterable[str] = (),
    other: dict | None = None,
) -> dict:
    """The create-issue `fields` payload for one row. `other` holds converted
    values for further fields (from plan_other_fields)."""
    carry = set(carry)
    fields: dict[str, Any] = {
        "project": {"key": project_key},
        "summary": row.summary,
        "issuetype": {"name": issue_type_of(row, carry)},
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
    for field_id, value in (other or {}).items():
        fields.setdefault(field_id, value)
    return fields


@dataclass
class OtherFieldsPlan:
    fields: list[dict]  # per row: field id -> payload
    notes: list[list[str]]  # per row: values not applied, with why
    ignored: list[str]  # columns not used at all, with why


def plan_other_fields(
    client: JiraClient,
    rows: list[ImportRow],
    project_key: str,
    headers: Iterable[str],
    carry: Iterable[str],
) -> OtherFieldsPlan:
    """Convert each row's values for the chosen extra columns into create
    payloads, using the project's create screen for the row's issue type."""
    # updater imports this module, so import it here
    from .updater import UserLookup

    carry = list(carry)
    plan = OtherFieldsPlan([{} for _ in rows], [[] for _ in rows], [])
    known = client.fields() if headers else []
    columns = _map_other_columns(headers, known, plan.ignored)
    if not columns:
        return plan

    # The create screen depends on issue type: ask once per type used.
    type_ids = {
        str(t.get("name", "")).lower(): str(t.get("id"))
        for t in client.create_issue_types(project_key)
    }
    screens: dict[str, dict | None] = {}
    for row in rows:
        name = issue_type_of(row, carry).lower()
        if name not in screens:
            type_id = type_ids.get(name)
            screens[name] = client.create_fields(project_key, type_id) if type_id else None

    # A column no screen has is reported once, not on every row.
    on_a_screen = {f for screen in screens.values() if screen for f in screen}
    for header, field_id in list(columns):
        if field_id not in on_a_screen:
            columns.remove((header, field_id))
            plan.ignored.append(f"{header} (not on the create screen)")

    users = UserLookup(client)
    for i, row in enumerate(rows):
        type_name = issue_type_of(row, carry)
        screen = screens[type_name.lower()]
        if screen is None:
            plan.notes[i].append(f"no issue type '{type_name}' in {project_key}")
            continue
        _convert_other_values(row, type_name, screen, columns, users, plan.fields[i], plan.notes[i])
    return plan


def _map_other_columns(
    headers: Iterable[str], known: list[dict], ignored: list[str]
) -> list[tuple[str, str]]:
    """(header, field id) for the columns that name a further field; the rest
    are appended to `ignored`, with why."""
    columns: list[tuple[str, str]] = []
    for header in headers:
        field_id, why = resolve_root(header.strip(), known)
        if not field_id:
            if why == "not on this Jira site":
                why = "not a field"
            ignored.append(f"{header} ({why})")
        elif field_id in CORE_FIELDS:
            ignored.append(f"{header} (set through Copy fields)")
        elif any(f == field_id for _, f in columns):
            ignored.append(f"{header} (same field as an earlier column)")
        else:
            columns.append((header, field_id))
    return columns


def _convert_other_values(
    row: ImportRow,
    type_name: str,
    screen: dict,
    columns: list[tuple[str, str]],
    users: Callable[[Any], str],
    fields: dict,
    notes: list[str],
) -> None:
    """Convert one row's values for the further columns into `fields`, noting
    the ones that can't be applied."""
    from .updater import Skip, _blank, convert, field_kind

    for header, field_id in columns:
        value = row.values.get(header)
        if _blank(value):
            continue
        meta = screen.get(field_id)
        if meta is None:
            notes.append(f"{header} (not on the {type_name} create screen)")
            continue
        kind = field_kind(field_id, meta.get("schema") or {})
        try:
            payload = convert(kind, field_id, value, None, meta, users)
        except Skip as e:
            notes.append(f"{header} ({e})")
            continue
        if payload is not None:
            fields[field_id] = payload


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
    other_fields: Iterable[str] = (),
    ignored: list[str] | None = None,
) -> list[ImportResult]:
    """Create one issue per row. `other_fields` names further columns to copy
    when the create screen has them; columns that can't be used at all are
    appended to `ignored`."""
    carry = list(carry)
    results = [ImportResult(row) for row in rows]
    other = plan_other_fields(client, rows, project_key, list(other_fields), carry)
    if ignored is not None:
        ignored.extend(other.ignored)
    for i, notes in enumerate(other.notes):
        results[i].notes = list(notes)
    for start in range(0, len(rows), BULK_CREATE_LIMIT):
        batch = list(range(start, min(start + BULK_CREATE_LIMIT, len(rows))))
        todo = []
        for i in batch:
            if rows[i].summary:
                todo.append(i)
            else:
                results[i].error = "no summary"
        if todo:
            payloads = [
                build_fields(rows[i], project_key, carry, extra_labels, other.fields[i])
                for i in todo
            ]
            _create_batch(client, payloads, [results[i] for i in todo])
        if progress:
            progress(batch[-1] + 1, len(rows))
    return results


def _create_batch(client: JiraClient, payloads: list[dict], results: list[ImportResult]) -> None:
    """Create one batch of issues, recording each one's key or error."""
    created, errors = client.bulk_create(payloads)
    failed = {e["failedElementNumber"]: _error_text(e) for e in errors}
    # Jira lists created issues in request order, skipping failures
    created_iter = iter(created)
    for n, result in enumerate(results):
        if n in failed:
            result.error = failed[n]
        else:
            issue = next(created_iter, None)
            result.created_key = issue["key"] if issue else ""
            if not issue:
                result.error = "not reported by Jira"
