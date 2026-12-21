import json
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from jirio.adf import text_to_adf
from jirio.client import JiraClient
from jirio.importer import ImportRow, load_rows
from jirio.updater import (
    Skip,
    UserLookup,
    apply_updates,
    convert,
    field_kind,
    map_columns,
    plan_row,
    prepare_updates,
)

BASE = "https://acme.atlassian.net/rest/api/3"


def client():
    return JiraClient("acme", "e", "t", sleep=lambda _: None)


def no_users(value):
    raise AssertionError("no user lookup expected")


# --- field kinds and conversion ---------------------------------------------


@pytest.mark.parametrize(
    "field_id, schema, kind",
    [
        ("summary", {"type": "string", "system": "summary"}, "text"),
        ("description", {"type": "string", "system": "description"}, "richtext"),
        ("customfield_1", {"type": "string", "custom": "x:textarea"}, "richtext"),
        ("customfield_2", {"type": "number"}, "number"),
        ("customfield_3", {"type": "array", "items": "json", "custom": "x:gh-sprint"}, "sprint"),
        ("fixVersions", {"type": "array", "items": "version"}, "named_list"),
        ("labels", {"type": "array", "items": "string"}, "strings"),
        ("assignee", {"type": "user"}, "user"),
        ("parent", {"type": "issuelink"}, "parent"),
        ("priority", {"type": "priority"}, "named"),
        ("customfield_4", {"type": "team"}, ""),
    ],
)
def test_field_kind(field_id, schema, kind):
    assert field_kind(field_id, schema) == kind


def test_convert_returns_none_when_unchanged():
    meta = {}
    assert convert("text", "summary", " Same ", "Same", meta, no_users) is None
    assert convert("number", "sp", "5.0", 5, meta, no_users) is None
    assert convert("date", "duedate", "2026-12-01T00:00", "2026-12-01", meta, no_users) is None
    stamp = "2026-11-23T10:00:00.000+0000"
    assert convert("datetime", "cf", "2026-11-23T10:00:00Z", stamp, meta, no_users) is None
    assert convert("strings", "labels", "b; a", ["a", "b"], meta, no_users) is None
    assert convert("parent", "parent", "a-1", {"key": "A-1"}, meta, no_users) is None
    # description compares as text, so a CSV round trip doesn't strip formatting
    rich = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": "Bold", "marks": [{"type": "strong"}]}],
            }
        ],
    }
    assert convert("richtext", "description", "Bold", rich, meta, no_users) is None


def test_convert_payloads():
    assert convert("text", "summary", "New", "Old", {}, no_users) == "New"
    assert convert("number", "sp", "8", 5, {}, no_users) == 8.0
    assert convert("richtext", "description", "a\nb", None, {}, no_users) == text_to_adf("a\nb")
    assert convert("strings", "labels", "needs review; x", [], {}, no_users) == [
        "needs_review",
        "x",
    ]
    assert convert("parent", "parent", "b-2", {"key": "A-1"}, {}, no_users) == {"key": "B-2"}
    assert convert("datetime", "cf", "2026-11-23T10:00:00+00:00", None, {}, no_users) == (
        "2026-11-23T10:00:00.000+0000"
    )


def test_convert_matches_allowed_values_case_insensitively():
    meta = {"allowedValues": [{"value": "Option A"}, {"value": "Option B"}]}
    assert convert("option", "cf", "option b", {"value": "Option A"}, meta, no_users) == {
        "value": "Option B"
    }
    assert convert("options", "cf", "option a; OPTION B", [], meta, no_users) == [
        {"value": "Option A"},
        {"value": "Option B"},
    ]
    with pytest.raises(Skip, match="no option 'Option C'"):
        convert("option", "cf", "Option C", None, meta, no_users)
    versions = {"allowedValues": [{"name": "1.0"}, {"name": "1.1"}]}
    assert convert("named_list", "fixVersions", "1.1", [{"name": "1.0"}], versions, no_users) == [
        {"name": "1.1"}
    ]
    with pytest.raises(Skip, match="no version '2.0'"):
        convert("named_list", "fixVersions", "2.0", [], versions, no_users)
    priorities = {"allowedValues": [{"name": "High"}, {"name": "Low"}]}
    assert convert("named", "priority", "low", {"name": "High"}, priorities, no_users) == {
        "name": "Low"
    }


def test_convert_users_and_sprints():
    users = {"Sam Smith": "acc-sam", "lee@example.com": "acc-lee"}.__getitem__
    assert convert("user", "assignee", "Sam Smith", None, {}, users) == {"accountId": "acc-sam"}
    assert convert("user", "assignee", "Sam Smith", {"accountId": "acc-sam"}, {}, users) is None
    assert convert("users", "cf", "Sam Smith; lee@example.com", [], {}, users) == [
        {"accountId": "acc-sam"},
        {"accountId": "acc-lee"},
    ]
    # JSON exports hold sprint objects: the last one is the current sprint
    sprints = [{"id": 1, "name": "S1"}, {"id": 2, "name": "S2"}]
    assert convert("sprint", "cf", sprints, [{"id": 1}], {}, no_users) == 2
    assert convert("sprint", "cf", "2", [{"id": 2}], {}, no_users) is None
    with pytest.raises(Skip, match="sprint id"):
        convert("sprint", "cf", "Sprint 7", [], {}, no_users)


def test_convert_rejects_bad_values():
    with pytest.raises(Skip, match="isn't a number"):
        convert("number", "sp", "lots", None, {}, no_users)
    with pytest.raises(Skip, match="isn't a date"):
        convert("date", "duedate", "next week", None, {}, no_users)
    with pytest.raises(Skip, match="can't be updated"):
        convert("", "cf", "x", None, {}, no_users)


@responses.activate
def test_user_lookup_needs_a_unique_match_and_caches():
    responses.get(
        f"{BASE}/user/search",
        json=[
            {"accountId": "a1", "displayName": "Sam Smith", "emailAddress": "sam@x.com"},
            {"accountId": "a2", "displayName": "Sam Smithers"},
        ],
    )
    responses.get(
        f"{BASE}/user/search",
        json=[
            {"accountId": "a3", "displayName": "Alex"},
            {"accountId": "a4", "displayName": "alex"},
        ],
    )
    lookup = UserLookup(client())
    assert lookup("sam smith") == "a1"
    assert lookup("Sam Smith") == "a1"  # cached: one request
    assert lookup({"accountId": "from-json"}) == "from-json"
    with pytest.raises(Skip, match="more than one user 'Alex'"):
        lookup("Alex")
    assert len(responses.calls) == 2
    assert parse_qs(urlparse(responses.calls[0].request.url).query)["query"] == ["sam smith"]


# --- planning ----------------------------------------------------------------

KNOWN = [
    {"id": "summary", "name": "Summary"},
    {"id": "status", "name": "Status"},
    {"id": "labels", "name": "Labels"},
    {"id": "created", "name": "Created"},
    {"id": "customfield_10016", "name": "Story Points"},
    {"id": "description", "name": "Description"},
]

EDITABLE = {
    "summary": {"name": "Summary", "schema": {"type": "string", "system": "summary"}},
    "labels": {"name": "Labels", "schema": {"type": "array", "items": "string"}},
    "customfield_10016": {"name": "Story Points", "schema": {"type": "number"}},
}


def test_map_columns():
    headers = ["Summary", "Epic", "status", "Story Points", "summary"]
    columns, ignored = map_columns(headers, KNOWN, include_status=True)
    assert [(c.header, c.field_id) for c in columns] == [
        ("Summary", "summary"),
        ("status", "status"),
        ("Story Points", "customfield_10016"),
    ]
    assert ignored == [
        "Epic (not a field, so can't be written back)",
        "summary (same field as an earlier column)",
    ]
    columns, _ = map_columns(headers, KNOWN, include_status=False)
    assert "status" not in [c.field_id for c in columns]


def _plan(values, current, extra=(), transitions=()):
    columns, _ = map_columns(list(values), KNOWN, include_status=True)
    row = ImportRow("A-1", values.get("Summary", ""), values=values)
    return plan_row(
        row, "A-1", current, EDITABLE, columns, list(extra), no_users, lambda key: list(transitions)
    )


def test_plan_row_changes_notes_and_blanks():
    plan = _plan(
        {"Summary": "New", "Story Points": "", "Description": "text", "Labels": "a"},
        {"summary": "Old", "customfield_10016": 3, "labels": ["a"], "status": {"name": "To Do"}},
    )
    assert plan.fields == {"summary": "New"}
    assert plan.changed == ["Summary"]
    assert plan.notes == ["Description (not on the edit screen)"]
    assert plan.describe() == (
        "will change: Summary; not applied: Description (not on the edit screen)"
    )


def test_plan_row_adds_extra_labels():
    plan = _plan({"Labels": "a; b"}, {"labels": ["a"]}, extra=["bulk edit"])
    assert plan.fields == {"labels": ["a", "b", "bulk_edit"]}
    assert plan.changed == ["Labels"]
    plan = _plan({"Summary": "S"}, {"summary": "S", "labels": ["a"]}, extra=["bulk edit"])
    assert plan.fields == {"labels": ["a", "bulk_edit"]}


TRANSITIONS = [
    {"id": "11", "name": "Start", "to": {"name": "In Progress"}},
    {"id": "31", "name": "Finish", "to": {"name": "Done"}},
]


def test_plan_row_status_transitions():
    current = {"status": {"name": "To Do"}}
    plan = _plan({"status": "done"}, current, transitions=TRANSITIONS)
    assert plan.transition == ("31", "Done")
    assert plan.has_changes
    assert plan.describe() == "status → Done"

    plan = _plan({"status": "Closed"}, current, transitions=TRANSITIONS)
    assert plan.transition is None
    assert not plan.has_changes
    assert plan.notes == ["status (no transition from To Do to Closed)"]

    plan = _plan({"status": "to do"}, current, transitions=[])
    assert plan.transition is None  # already there
    assert not plan.notes


@responses.activate
def test_prepare_updates(tmp_path):
    path = tmp_path / "in.csv"
    path.write_text(
        "key,Summary,status,Created,Epic\n"
        "A-1,Renamed,Done,2020-01-01,Epic name\n"
        "A-2,Same,,2020-01-01,\n"
        "B-1,Other project,,,\n"
        "A-9,Missing,,,\n"
        "A-1,Duplicate,,,\n"
        ",No key,,,\n"
    )
    rows = load_rows(path)
    responses.get(f"{BASE}/field", json=KNOWN)
    responses.post(
        f"{BASE}/issue/bulkfetch",
        json={
            "issues": [
                {
                    "key": "A-1",
                    "fields": {
                        "summary": "Old",
                        "status": {"name": "To Do"},
                        "project": {"key": "A"},
                        "issuetype": {"name": "Story"},
                    },
                },
                {
                    "key": "A-2",
                    "fields": {
                        "summary": "Same",
                        "status": {"name": "To Do"},
                        "project": {"key": "A"},
                        "issuetype": {"name": "Story"},
                    },
                },
                {
                    "key": "B-1",
                    "fields": {
                        "summary": "x",
                        "status": {"name": "To Do"},
                        "project": {"key": "B"},
                        "issuetype": {"name": "Bug"},
                    },
                },
            ],
            "issueErrors": [],
        },
    )
    responses.get(f"{BASE}/issue/A-1/editmeta", json={"fields": EDITABLE})
    responses.get(f"{BASE}/issue/B-1/editmeta", json={"fields": {}})
    responses.get(f"{BASE}/issue/A-1/transitions", json={"transitions": TRANSITIONS})

    plans, ignored = prepare_updates(client(), rows, ["Summary", "status", "Created", "Epic"], [])

    requested = json.loads(responses.calls[1].request.body)
    assert requested["issueIdsOrKeys"] == ["A-1", "A-2", "B-1", "A-9"]
    assert requested["fields"] == ["project", "issuetype", "status", "labels", "summary", "created"]
    # one editmeta per project + issue type, not per issue
    assert [c.request.url for c in responses.calls].count(f"{BASE}/issue/A-1/editmeta") == 1
    assert ignored == ["Epic (not a field, so can't be written back)", "Created (not editable)"]

    a1, a2, b1, missing, dup, nokey = plans
    assert a1.fields == {"summary": "Renamed"}
    assert a1.transition == ("31", "Done")
    assert not a2.has_changes
    assert a2.describe() == "no change"
    assert b1.notes == ["Summary (not on the edit screen)"]
    assert not b1.has_changes
    assert "not found" in missing.error
    assert dup.error == "key appears earlier in the file"
    assert nokey.error == "no key"


@responses.activate
def test_apply_edits_then_transitions_and_keeps_going():
    rows = [ImportRow("A-1", "x"), ImportRow("A-2", "y"), ImportRow("A-3", "z")]
    from jirio.updater import UpdatePlan

    plans = [
        UpdatePlan(rows[0], "A-1", fields={"summary": "x"}, transition=("31", "Done")),
        UpdatePlan(rows[1], "A-2", fields={"summary": "y"}, transition=("31", "Done")),
        UpdatePlan(rows[2], "A-3"),  # nothing to do
    ]
    responses.put(f"{BASE}/issue/A-1", status=204)
    responses.post(f"{BASE}/issue/A-1/transitions", status=204)
    responses.put(f"{BASE}/issue/A-2", status=400, json={"errors": {"summary": "too long"}})

    apply_updates(client(), plans)

    sent = [(c.request.method, c.request.url.removeprefix(BASE)) for c in responses.calls]
    assert sent == [
        ("PUT", "/issue/A-1"),
        ("POST", "/issue/A-1/transitions"),
        ("PUT", "/issue/A-2"),  # failed edit: no transition attempted
    ]
    assert json.loads(responses.calls[1].request.body) == {"transition": {"id": "31"}}
    assert plans[0].done
    assert not plans[0].error
    assert not plans[1].done
    assert "too long" in plans[1].error
    assert not plans[2].done


BOLD = {
    "type": "doc",
    "version": 1,
    "content": [
        {
            "type": "paragraph",
            "content": [{"type": "text", "text": "Bold", "marks": [{"type": "strong"}]}],
        }
    ],
}


def test_json_rich_text_compares_formatting():
    plain = text_to_adf("Bold")
    # from JSON (ADF), a formatting-only difference is a change...
    assert convert("richtext", "description", BOLD, plain, {}, no_users) == BOLD
    assert convert("richtext", "description", BOLD, BOLD, {}, no_users) is None
    # ...but not Jira's per-fetch localIds
    with_ids = json.loads(json.dumps(BOLD))
    with_ids["content"][0]["attrs"] = {"localId": "abc-123"}
    assert convert("richtext", "description", BOLD, with_ids, {}, no_users) is None
    # from CSV (plain text) formatting can't be expressed, so equal text is no change
    assert convert("richtext", "description", "Bold", BOLD, {}, no_users) is None


def test_issue_type_column_is_reported_once():
    columns, ignored = map_columns(["issuetype", "summary"], [*KNOWN, {"id": "issuetype"}], True)
    assert [c.field_id for c in columns] == ["summary"]
    assert ignored == ["issuetype (an edit can't change the issue type; it needs a move)"]


def test_rich_text_is_repaired_or_rejected_before_sending():
    cell = {"type": "paragraph", "content": [{"type": "text", "text": "x"}]}
    broken = {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "table",
                "content": [
                    {"type": "tableRow", "content": [{"type": "tableCell", "content": cell}]}
                ],
            }
        ],
    }
    sent = convert("richtext", "cf", broken, None, {}, no_users)
    assert sent["content"][0]["content"][0]["content"][0]["content"] == [cell]

    unfixable = {"type": "doc", "version": 1, "content": [{"type": "text", "text": ""}]}
    with pytest.raises(Skip, match="invalid rich text: doc > text: text node without text"):
        convert("richtext", "cf", unfixable, None, {}, no_users)


@responses.activate
def test_apply_retries_without_the_fields_jira_rejects():
    from jirio.updater import UpdatePlan

    plan = UpdatePlan(
        ImportRow("A-1", "x"), "A-1", fields={"summary": "New", "customfield_1": {"type": "doc"}}
    )
    responses.put(
        f"{BASE}/issue/A-1",
        status=400,
        json={"errors": {"customfield_1": "Operation value must be an Atlassian Document"}},
    )
    responses.put(f"{BASE}/issue/A-1", status=204)

    apply_updates(client(), [plan])

    assert json.loads(responses.calls[1].request.body) == {"fields": {"summary": "New"}}
    assert plan.done
    assert not plan.error
    assert plan.notes == ["customfield_1 (Jira: Operation value must be an Atlassian Document)"]
    assert plan.describe() == (
        "changed: summary; not applied: customfield_1 (Jira: Operation value must be an "
        "Atlassian Document)"
    )


@responses.activate
def test_apply_does_not_retry_when_every_field_is_rejected():
    from jirio.updater import UpdatePlan

    plan = UpdatePlan(ImportRow("A-1", "x"), "A-1", fields={"summary": "New"})
    responses.put(f"{BASE}/issue/A-1", status=400, json={"errors": {"summary": "too long"}})
    apply_updates(client(), [plan])
    assert len(responses.calls) == 1
    assert not plan.done
    assert "too long" in plan.error
