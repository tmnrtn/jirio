"""Update existing issues from a jirio JSON or CSV file, matched on key.

Planning is separate from applying so the changes can be previewed first:
plan_updates() compares each row with the issue's current values and keeps
only the fields that differ. A blank value means "no change", so a sheet with
gaps can't wipe data. Issue type and status can't be changed by an edit
(they need a move or a workflow transition), so they're never touched.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import requests

from .adf import adf_to_text
from .client import BULK_FETCH_LIMIT, JiraClient, JiraError
from .exporter import flatten
from .importer import ImportRow

UPDATABLE_FIELDS = ["summary", "description", "priority", "labels", "components", "duedate"]

Progress = Callable[[int, int], None]


@dataclass
class UpdatePlan:
    row: ImportRow
    key: str
    fields: dict = field(default_factory=dict)  # only what changes
    error: str = ""
    done: bool = False

    @property
    def changed(self) -> list[str]:
        return list(self.fields)


def fetch_current(
    client: JiraClient, keys: list[str], progress: Progress | None = None
) -> dict[str, dict]:
    """Current values of the updatable fields, by key. Missing keys are absent."""
    current: dict[str, dict] = {}
    for start in range(0, len(keys), BULK_FETCH_LIMIT):
        batch = keys[start : start + BULK_FETCH_LIMIT]
        issues, _ = client.bulk_fetch(batch, UPDATABLE_FIELDS)
        for issue in issues:
            current[issue["key"].upper()] = issue.get("fields", {})
        if progress:
            progress(min(start + BULK_FETCH_LIMIT, len(keys)), len(keys))
    return current


def _names(values) -> set[str]:
    return {flatten(v) for v in values or []} - {""}


def plan_updates(
    rows: list[ImportRow],
    current: dict[str, dict],
    carry: Iterable[str],
    extra_labels: Iterable[str] = (),
) -> list[UpdatePlan]:
    carry = set(carry)
    extra = [label.strip().replace(" ", "_") for label in extra_labels if label.strip()]
    plans: list[UpdatePlan] = []
    seen: set[str] = set()
    for row in rows:
        key = row.source_key.strip().upper()
        plan = UpdatePlan(row, key)
        plans.append(plan)
        if not key:
            plan.error = "no key"
            continue
        if key in seen:
            plan.error = "key appears earlier in the file"
            continue
        seen.add(key)
        now = current.get(key)
        if now is None:
            plan.error = "not found on this site (or no permission)"
            continue

        changes = plan.fields
        if "summary" in carry and row.summary and row.summary != (now.get("summary") or ""):
            changes["summary"] = row.summary
        if "description" in carry and row.description:
            # compare as text: CSV can't carry formatting, so equal text is no change
            if adf_to_text(row.description) != adf_to_text(now.get("description")):
                changes["description"] = row.description
        if "priority" in carry and row.priority:
            if row.priority != flatten(now.get("priority")):
                changes["priority"] = {"name": row.priority}
        if "components" in carry and row.components:
            if set(row.components) != _names(now.get("components")):
                changes["components"] = [{"name": c} for c in row.components]
        if "duedate" in carry and row.duedate:
            if row.duedate[:10] != (now.get("duedate") or ""):
                changes["duedate"] = row.duedate[:10]
        old_labels = _names(now.get("labels"))
        new_labels = (
            {label.replace(" ", "_") for label in row.labels}
            if "labels" in carry and row.labels
            else set(old_labels)
        )
        new_labels |= set(extra)
        if new_labels != old_labels:
            changes["labels"] = sorted(new_labels)
    return plans


def apply_updates(
    client: JiraClient, plans: list[UpdatePlan], progress: Progress | None = None
) -> list[UpdatePlan]:
    todo = [p for p in plans if p.fields and not p.error]
    for n, plan in enumerate(todo, 1):
        try:
            client.edit_issue(plan.key, plan.fields)
            plan.done = True
        except (JiraError, requests.RequestException) as e:  # one bad issue mustn't stop the rest
            plan.error = str(e)
        if progress:
            progress(n, len(todo))
    return plans
