import json

import responses

from jirio.adf import text_to_adf
from jirio.client import JiraClient
from jirio.importer import ImportRow
from jirio.updater import UPDATABLE_FIELDS, apply_updates, fetch_current, plan_updates

BASE = "https://acme.atlassian.net/rest/api/3"

CURRENT = {
    "A-1": {
        "summary": "Old title",
        "description": text_to_adf("Same text"),
        "priority": {"name": "High"},
        "labels": ["x", "y"],
        "components": [{"name": "API"}],
        "duedate": "2026-12-01",
    },
    "A-2": {"summary": "Untouched", "labels": []},
}


def client():
    return JiraClient("acme", "e", "t", sleep=lambda _: None)


def row(key, **kw):
    return ImportRow(source_key=key, summary=kw.pop("summary", ""), **kw)


def test_only_differences_are_planned():
    plans = plan_updates(
        [
            row(
                "a-1",  # keys match case-insensitively
                summary="New title",
                description=text_to_adf("Same text"),  # same text: no change
                priority="High",  # same: no change
                labels=["y", "x"],  # same set: no change
                components=["API", "UI"],
                duedate="2027-01-15T00:00:00",
            ),
            row("A-2", summary="Untouched"),
        ],
        CURRENT,
        UPDATABLE_FIELDS,
    )
    assert plans[0].key == "A-1"
    assert plans[0].fields == {
        "summary": "New title",
        "components": [{"name": "API"}, {"name": "UI"}],
        "duedate": "2027-01-15",
    }
    assert plans[1].fields == {} and not plans[1].error


def test_blank_values_leave_fields_alone():
    plans = plan_updates([row("A-1")], CURRENT, UPDATABLE_FIELDS)
    assert plans[0].fields == {}


def test_unticked_fields_are_ignored():
    plans = plan_updates([row("A-1", summary="New", priority="Low")], CURRENT, ["priority"])
    assert plans[0].fields == {"priority": {"name": "Low"}}


def test_extra_label_is_added_to_existing_labels():
    plans = plan_updates([row("A-1"), row("A-2")], CURRENT, UPDATABLE_FIELDS, ["bulk edit"])
    assert plans[0].fields == {"labels": ["bulk_edit", "x", "y"]}
    assert plans[1].fields == {"labels": ["bulk_edit"]}


def test_row_problems_are_reported():
    plans = plan_updates(
        [
            row("", summary="s"),
            row("A-9", summary="s"),
            row("A-2", summary="a"),
            row("A-2", summary="b"),
        ],
        CURRENT,
        UPDATABLE_FIELDS,
    )
    assert plans[0].error == "no key"
    assert "not found" in plans[1].error
    assert not plans[2].error
    assert plans[3].error == "key appears earlier in the file"


@responses.activate
def test_fetch_current_batches_and_skips_missing_keys():
    keys = [f"A-{n}" for n in range(150)]
    responses.post(
        f"{BASE}/issue/bulkfetch",
        json={"issues": [{"key": "A-1", "fields": {"summary": "s"}}], "issueErrors": ["A-0"]},
    )
    responses.post(f"{BASE}/issue/bulkfetch", json={"issues": [], "issueErrors": []})
    seen = []
    current = fetch_current(client(), keys, lambda d, t: seen.append((d, t)))
    assert current == {"A-1": {"summary": "s"}}
    first = json.loads(responses.calls[0].request.body)
    assert len(first["issueIdsOrKeys"]) == 100 and first["fields"] == UPDATABLE_FIELDS
    assert seen == [(100, 150), (150, 150)]


@responses.activate
def test_apply_sends_only_changes_and_keeps_going_after_a_failure():
    plans = plan_updates(
        [row("A-1", summary="New"), row("A-2", summary="Renamed"), row("A-2", summary="dup")],
        CURRENT,
        UPDATABLE_FIELDS,
    )
    responses.put(f"{BASE}/issue/A-1", status=400, json={"errors": {"summary": "too long"}})
    responses.put(f"{BASE}/issue/A-2", status=204)

    apply_updates(client(), plans)

    assert [c.request.url.rsplit("/", 1)[-1] for c in responses.calls] == ["A-1", "A-2"]
    assert json.loads(responses.calls[1].request.body) == {"fields": {"summary": "Renamed"}}
    assert "too long" in plans[0].error and not plans[0].done
    assert plans[1].done and not plans[1].error
    assert not plans[2].done  # the duplicate row is never sent
