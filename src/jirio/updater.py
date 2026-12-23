"""Update existing issues from a jirio JSON or CSV file, matched on key.

Any column that names a field on the site (by id or display name) can update
it, provided the field is on the issue's edit screen. Each value is converted
to the shape Jira expects for the field's type, and compared with the issue's
current value so that only real changes are sent.

Rules:
- a blank value means "no change", so a sheet with gaps can't wipe data
- labels in the file replace the issue's labels; extra labels are added
- users are matched by display name or email; JSON exports carry account ids
- status is changed by a workflow transition to the named status, and only if
  one is available from the current status
- columns that aren't fields (such as labelled paths like Epic=parent.summary)
  can't be written back and are ignored

prepare_updates() does all the reading and planning, so the changes can be
previewed; apply_updates() sends them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import requests

from .adf import adf_problems, adf_to_text, is_adf, repair_adf, text_to_adf
from .client import BULK_FETCH_LIMIT, JiraClient, JiraError
from .exporter import flatten
from .fieldspec import resolve_root
from .importer import ImportRow

Progress = Callable[[int, int], None]

# Fetched with every issue: needed to plan, whatever the file's columns
CONTEXT_FIELDS = ["project", "issuetype", "status", "labels"]


# In editmeta, but an edit can't change them
NOT_EDITABLE = {
    "issuetype": "an edit can't change the issue type; it needs a move",
    "project": "an edit can't move an issue to another project",
}


class Skip(Exception):
    """A value that can't be applied; the rest of the row still is."""


@dataclass
class Column:
    header: str  # as in the file
    field_id: str


@dataclass
class UpdatePlan:
    row: ImportRow
    key: str
    fields: dict = field(default_factory=dict)  # only what changes
    names: dict = field(default_factory=dict)  # field id -> display name, for the preview
    transition: tuple[str, str] | None = None  # (transition id, target status)
    notes: list[str] = field(default_factory=list)  # values skipped, with why
    error: str = ""  # the whole row is skipped
    done: bool = False

    @property
    def changed(self) -> list[str]:
        return [self.names.get(f, f) for f in self.fields]

    @property
    def has_changes(self) -> bool:
        return bool(self.fields or self.transition) and not self.error

    def describe(self) -> str:
        if self.error:
            return f"skip: {self.error}"
        parts = []
        if self.changed:
            parts.append(("changed: " if self.done else "will change: ") + ", ".join(self.changed))
        if self.transition:
            parts.append(f"status → {self.transition[1]}")
        if self.notes:
            parts.append("not applied: " + "; ".join(self.notes))
        return "; ".join(parts) or "no change"


# --- values ------------------------------------------------------------------


def _blank(value: Any) -> bool:
    return (
        value is None
        or value == ""
        or value == []
        or (isinstance(value, str) and not value.strip())
    )


def _items(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [part.strip() for part in value.split(";") if part.strip()]
    return [value]


def _parse_datetime(text: str) -> datetime:
    text = text.strip().replace(" ", "T", 1)
    if len(text) >= 5 and text[-5] in "+-" and text[-4:].isdigit():  # +0000 -> +00:00
        text = f"{text[:-2]}:{text[-2:]}"
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.astimezone()  # naive = local time


def _adf_key(node: Any) -> Any:
    """ADF for comparison: Jira stamps some nodes with a fresh localId each
    time, which isn't content."""
    if isinstance(node, dict):
        out = {k: _adf_key(v) for k, v in node.items() if k != "localId"}
        if out.get("attrs") == {}:
            del out["attrs"]
        return out
    if isinstance(node, list):
        return [_adf_key(v) for v in node]
    return node


def field_kind(field_id: str, schema: dict) -> str:
    kind, items = schema.get("type", ""), schema.get("items", "")
    custom, system = schema.get("custom", ""), schema.get("system", "")
    if field_id == "parent" or system == "parent":
        return "parent"
    if custom.endswith(":gh-sprint"):
        return "sprint"
    if kind == "string":
        rich = system in ("description", "environment") or custom.endswith(":textarea")
        return "richtext" if rich else "text"
    if kind == "array":
        return {
            "option": "options",
            "string": "strings",
            "component": "named_list",
            "version": "named_list",
            "user": "users",
        }.get(items, "")
    if kind in ("priority", "resolution"):
        return "named"
    if kind in ("number", "date", "datetime", "option", "user"):
        return kind
    return ""


def _canonical(name: str, allowed: list[dict] | None, attr: str, what: str) -> str:
    """The allowed value matching name (any case), so typos are caught in the
    preview rather than by Jira. Without a list of allowed values, trust it."""
    if not allowed:
        return name
    for option in allowed:
        if str(option.get(attr, "")).lower() == name.lower():
            return str(option[attr])
    raise Skip(f"no {what} '{name}'")


class UserLookup:
    """Display name or email -> account id, cached, unique matches only."""

    def __init__(self, client: JiraClient):
        self.client = client
        self.cache: dict[str, str] = {}

    def __call__(self, value: Any) -> str:
        if isinstance(value, dict) and value.get("accountId"):
            return value["accountId"]
        name = flatten(value).strip()
        if name.lower() not in self.cache:
            users = self.client.find_users(name)
            matches = {
                u["accountId"]
                for u in users
                if name.lower()
                in ((u.get("displayName") or "").lower(), (u.get("emailAddress") or "").lower())
            }
            if len(matches) != 1:
                raise Skip(f"{'more than one' if matches else 'no'} user '{name}'")
            self.cache[name.lower()] = matches.pop()
        return self.cache[name.lower()]


# Each converter takes (field_id, value, current, allowed, users) and returns
# the payload for the field, or None when it already has this value.


def _convert_text(field_id, value, current, allowed, users) -> Any:
    new = flatten(value).strip()
    return None if new == (current or "").strip() else new


def _convert_richtext(field_id, value, current, allowed, users) -> Any:
    if is_adf(value):
        value = repair_adf(value)
        problems = adf_problems(value)
        if problems:  # Jira would reject the whole edit, not just this field
            more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
            raise Skip(f"invalid rich text: {problems[0]}{more}")
        # JSON carries the formatting, so a formatting-only edit is a change
        return None if _adf_key(value) == _adf_key(current) else value
    new = text_to_adf(flatten(value))
    # a CSV can't hold formatting, so equal text is no change (and the
    # issue's formatting survives a round trip)
    return None if adf_to_text(new) == adf_to_text(current) else new


def _convert_number(field_id, value, current, allowed, users) -> Any:
    try:
        new = float(flatten(value))
    except ValueError:
        raise Skip(f"'{flatten(value)}' isn't a number") from None
    return None if current is not None and float(current) == new else new


def _convert_date(field_id, value, current, allowed, users) -> Any:
    new = flatten(value).strip()[:10]
    try:
        date.fromisoformat(new)
    except ValueError:
        raise Skip(f"'{new}' isn't a date (YYYY-MM-DD)") from None
    return None if (current or "").startswith(new) else new


def _convert_datetime(field_id, value, current, allowed, users) -> Any:
    try:
        new = _parse_datetime(flatten(value))
    except ValueError:
        raise Skip(f"'{flatten(value)}' isn't a date and time") from None
    if current and _parse_datetime(current) == new:
        return None
    return new.strftime("%Y-%m-%dT%H:%M:%S.000%z")


def _convert_option(field_id, value, current, allowed, users) -> Any:
    new = _canonical(flatten(value), allowed, "value", "option")
    return None if flatten(current).lower() == new.lower() else {"value": new}


def _convert_named(field_id, value, current, allowed, users) -> Any:
    new = _canonical(flatten(value), allowed, "name", field_id)
    return None if flatten(current).lower() == new.lower() else {"name": new}


def _convert_options(field_id, value, current, allowed, users) -> Any:
    new = [_canonical(flatten(v), allowed, "value", "option") for v in _items(value)]
    same = {n.lower() for n in new} == {flatten(c).lower() for c in current or []}
    return None if same else [{"value": n} for n in new]


def _convert_named_list(field_id, value, current, allowed, users) -> Any:
    what = "version" if "ersion" in field_id else "component"
    new = [_canonical(flatten(v), allowed, "name", what) for v in _items(value)]
    same = {n.lower() for n in new} == {flatten(c).lower() for c in current or []}
    return None if same else [{"name": n} for n in new]


def _convert_strings(field_id, value, current, allowed, users) -> Any:
    new = [flatten(v) for v in _items(value)]
    if field_id == "labels":
        new = [label.replace(" ", "_") for label in new]  # labels can't hold spaces
    return None if set(new) == set(current or []) else sorted(set(new))


def _convert_user(field_id, value, current, allowed, users) -> Any:
    new = users(value)
    return None if (current or {}).get("accountId") == new else {"accountId": new}


def _convert_users(field_id, value, current, allowed, users) -> Any:
    new = [users(v) for v in _items(value)]
    same = set(new) == {c.get("accountId") for c in current or []}
    return None if same else [{"accountId": a} for a in new]


def _convert_parent(field_id, value, current, allowed, users) -> Any:
    new = flatten(value).strip().upper()
    return None if flatten(current).upper() == new else {"key": new}


def _convert_sprint(field_id, value, current, allowed, users) -> Any:
    sprints = value if isinstance(value, list) else [value]
    last = sprints[-1]  # JSON holds every sprint the issue was in; the last is current
    sprint_id = last.get("id") if isinstance(last, dict) else flatten(last).strip()
    if not str(sprint_id).isdigit():
        raise Skip(f"give the sprint id, not '{sprint_id}'")
    new = int(sprint_id)
    return None if new in {s.get("id") for s in current or []} else new


_CONVERTERS: dict[str, Callable[..., Any]] = {
    "text": _convert_text,
    "richtext": _convert_richtext,
    "number": _convert_number,
    "date": _convert_date,
    "datetime": _convert_datetime,
    "option": _convert_option,
    "named": _convert_named,
    "options": _convert_options,
    "named_list": _convert_named_list,
    "strings": _convert_strings,
    "user": _convert_user,
    "users": _convert_users,
    "parent": _convert_parent,
    "sprint": _convert_sprint,
}


def convert(
    kind: str, field_id: str, value: Any, current: Any, meta: dict, users: Callable[[Any], str]
) -> Any:
    """The payload for one field, or None when it already has this value."""
    converter = _CONVERTERS.get(kind)
    if converter is None:
        raise Skip("this field type can't be updated")
    return converter(field_id, value, current, meta.get("allowedValues"), users)


# --- planning ----------------------------------------------------------------


def map_columns(
    headers: list[str], known: list[dict], include_status: bool
) -> tuple[list[Column], list[str]]:
    """Columns that name a field, and notes for the ones that don't."""
    columns: list[Column] = []
    ignored: list[str] = []
    for header in headers:
        field_id, why = resolve_root(header.strip(), known)
        if not field_id:
            if why == "not on this Jira site":
                why = "not a field, so can't be written back"
            ignored.append(f"{header} ({why})")
        elif field_id == "status" and not include_status:
            continue
        elif field_id in NOT_EDITABLE:
            ignored.append(f"{header} ({NOT_EDITABLE[field_id]})")
        elif any(c.field_id == field_id for c in columns):
            ignored.append(f"{header} (same field as an earlier column)")
        else:
            columns.append(Column(header, field_id))
    return columns, ignored


def plan_row(
    row: ImportRow,
    key: str,
    current: dict,
    editable: dict,
    columns: list[Column],
    extra_labels: list[str],
    users: Callable[[Any], str],
    transitions: Callable[[str], list[dict]],
) -> UpdatePlan:
    plan = UpdatePlan(row, key)
    for column in columns:
        value = row.values.get(column.header)
        if _blank(value):
            continue
        if column.field_id == "status":
            _plan_transition(plan, flatten(value).strip(), current, transitions)
            continue
        meta = editable.get(column.field_id)
        if meta is None:
            plan.notes.append(f"{column.header} (not on the edit screen)")
            continue
        kind = field_kind(column.field_id, meta.get("schema") or {})
        try:
            payload = convert(
                kind, column.field_id, value, current.get(column.field_id), meta, users
            )
        except Skip as e:
            plan.notes.append(f"{column.header} ({e})")
            continue
        if payload is not None:
            plan.fields[column.field_id] = payload
            plan.names[column.field_id] = meta.get("name") or column.field_id

    _plan_extra_labels(plan, current, editable, extra_labels)
    return plan


def _plan_extra_labels(
    plan: UpdatePlan, current: dict, editable: dict, extra_labels: list[str]
) -> None:
    extra = [label.strip().replace(" ", "_") for label in extra_labels if label.strip()]
    if not extra:
        return
    if "labels" not in editable:
        plan.notes.append("Add label (labels not on the edit screen)")
        return
    now = set(current.get("labels") or [])
    target = set(plan.fields.get("labels", now)) | set(extra)
    if target != now:
        plan.names.setdefault("labels", editable["labels"].get("name") or "labels")
        plan.fields["labels"] = sorted(target)


def _plan_transition(plan: UpdatePlan, target: str, current: dict, transitions) -> None:
    now = flatten(current.get("status"))
    if now.lower() == target.lower():
        return
    for t in transitions(plan.key):
        if flatten(t.get("to")).lower() == target.lower():
            plan.transition = (t["id"], flatten(t.get("to")))
            return
    plan.notes.append(f"status (no transition from {now} to {target})")


def prepare_updates(
    client: JiraClient,
    rows: list[ImportRow],
    headers: list[str],
    extra_labels: list[str],
    progress: Progress | None = None,
) -> tuple[list[UpdatePlan], list[str]]:
    """Read everything needed and plan each row. Returns (plans, ignored
    columns). Nothing is changed in Jira."""
    include_status = any(h.strip().lower() == "status" for h in headers)
    columns, ignored = map_columns(headers, client.fields(), include_status)

    keys = list(dict.fromkeys(k for row in rows if (k := row.source_key.strip().upper())))
    wanted = list(dict.fromkeys([*CONTEXT_FIELDS, *(c.field_id for c in columns)]))
    current = _fetch_current(client, keys, wanted, progress)

    # The edit screen depends on project and issue type: ask once per pair.
    screens: dict[tuple[str, str], dict] = {}
    for key, fields in current.items():
        screen = (flatten(fields.get("project")), flatten(fields.get("issuetype")))
        if screen not in screens:
            screens[screen] = client.editmeta(key)

    # A column no screen can edit is reported once, not on every row.
    editable_anywhere = {f for meta in screens.values() for f in meta} | {"status"}
    if current:
        not_editable = [c for c in columns if c.field_id not in editable_anywhere]
        columns = [c for c in columns if c.field_id in editable_anywhere]
        ignored.extend(f"{c.header} (not editable)" for c in not_editable)

    users = UserLookup(client)
    plans: list[UpdatePlan] = []
    seen: set[str] = set()
    for row in rows:
        key = row.source_key.strip().upper()
        error = _row_error(key, seen, current)
        if error:
            plans.append(UpdatePlan(row, key, error=error))
            continue
        seen.add(key)
        fields = current[key]
        screen = screens[(flatten(fields.get("project")), flatten(fields.get("issuetype")))]
        plans.append(
            plan_row(row, key, fields, screen, columns, extra_labels, users, client.transitions)
        )
    return plans, ignored


def _row_error(key: str, seen: set[str], current: dict[str, dict]) -> str:
    """Why a row can't be planned at all, or "" when it can."""
    if not key:
        return "no key"
    if key in seen:
        return "key appears earlier in the file"
    if key not in current:
        return "not found on this site (or no permission)"
    return ""


def _fetch_current(
    client: JiraClient, keys: list[str], wanted: list[str], progress: Progress | None
) -> dict[str, dict]:
    """Each issue's current fields, by key."""
    current: dict[str, dict] = {}
    for start in range(0, len(keys), BULK_FETCH_LIMIT):
        issues, _ = client.bulk_fetch(keys[start : start + BULK_FETCH_LIMIT], wanted)
        for issue in issues:
            current[issue["key"].upper()] = issue.get("fields", {})
        if progress:
            progress(min(start + BULK_FETCH_LIMIT, len(keys)), len(keys))
    return current


def apply_updates(
    client: JiraClient, plans: list[UpdatePlan], progress: Progress | None = None
) -> list[UpdatePlan]:
    """Edit fields first, then transition: a transition may check the fields."""
    todo = [p for p in plans if p.has_changes]
    for n, plan in enumerate(todo, 1):
        try:
            if plan.fields:
                _edit(client, plan)
            if plan.transition:
                client.transition(plan.key, plan.transition[0])
            plan.done = True
        except (JiraError, requests.RequestException) as e:  # one failure mustn't stop the rest
            plan.error = str(e)
        if progress:
            progress(n, len(todo))
    return plans


def _edit(client: JiraClient, plan: UpdatePlan) -> None:
    """Jira rejects a whole edit when any field is bad. If it names the bad
    fields, drop just those (noting why) and send the rest once more."""
    try:
        client.edit_issue(plan.key, plan.fields)
    except JiraError as e:
        bad = set(e.field_errors) & set(plan.fields)
        if e.status != 400 or not bad or bad == set(plan.fields):
            raise
        for field_id in bad:
            del plan.fields[field_id]
            plan.notes.append(
                f"{plan.names.get(field_id, field_id)} (Jira: {e.field_errors[field_id]})"
            )
        client.edit_issue(plan.key, plan.fields)
