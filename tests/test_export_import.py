import json

import responses

from jirio.adf import text_to_adf
from jirio.client import JiraClient
from jirio.exporter import csv_columns, flatten, write_csv, write_json
from jirio.fieldspec import Column, plan_fields
from jirio.importer import build_fields, import_rows, load_rows

BASE = "https://acme.atlassian.net/rest/api/3"

ISSUES = [
    {
        "key": "SRC-1",
        "fields": {
            "summary": "First",
            "issuetype": {"name": "Bug"},
            "status": {"name": "In Progress"},
            "priority": {"name": "High"},
            "assignee": {"displayName": "Sam", "accountId": "abc"},
            "labels": ["backend", "urgent"],
            "components": [{"name": "API"}],
            "parent": {"key": "SRC-0"},
            "duedate": "2026-12-01",
            "description": text_to_adf("Broken\nbadly"),
            "customfield_1": {"value": "Option A"},
        },
    },
    {"key": "SRC-2", "fields": {"summary": "Second", "issuetype": {"name": "Story"}}},
]
FIELDS = list(ISSUES[0]["fields"])


def test_flatten():
    f = ISSUES[0]["fields"]
    assert flatten(f["assignee"]) == "Sam"
    assert flatten(f["parent"]) == "SRC-0"
    assert flatten(f["labels"]) == "backend; urgent"
    assert flatten(f["components"]) == "API"
    assert flatten(f["customfield_1"]) == "Option A"
    assert flatten(f["description"]) == "Broken\nbadly"
    assert flatten(None) == ""
    assert flatten(3.0) == "3.0"


def test_json_round_trip_keeps_rich_text(tmp_path):
    path = tmp_path / "out.json"
    write_json(
        path, ISSUES, site="https://acme.atlassian.net", jql="x", entries=FIELDS, request=FIELDS
    )
    rows = load_rows(path)
    assert [r.source_key for r in rows] == ["SRC-1", "SRC-2"]
    first = rows[0]
    assert (first.summary, first.issuetype, first.priority) == ("First", "Bug", "High")
    assert first.labels == ["backend", "urgent"]
    assert first.components == ["API"]
    assert first.description == ISSUES[0]["fields"]["description"]


def test_csv_round_trip(tmp_path):
    path = tmp_path / "out.csv"
    write_csv(path, ISSUES, [Column(f, f) for f in FIELDS])
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")  # BOM for Excel
    rows = load_rows(path)
    first = rows[0]
    assert (first.source_key, first.summary, first.issuetype) == ("SRC-1", "First", "Bug")
    assert first.labels == ["backend", "urgent"]
    assert first.components == ["API"]
    assert first.description == text_to_adf("Broken\nbadly")
    assert rows[1].labels == []
    assert rows[1].description is None


def test_build_fields_respects_carry_and_extra_label(tmp_path):
    path = tmp_path / "out.json"
    write_json(path, ISSUES, site="s", jql="x", entries=FIELDS, request=FIELDS)
    row = load_rows(path)[0]

    full = build_fields(
        row,
        "DST",
        ["issuetype", "priority", "labels", "components", "duedate", "description"],
        ["moved from src"],
    )
    assert full["project"] == {"key": "DST"}
    assert full["issuetype"] == {"name": "Bug"}
    assert full["priority"] == {"name": "High"}
    assert full["labels"] == ["backend", "urgent", "moved_from_src"]
    assert full["components"] == [{"name": "API"}]
    assert full["duedate"] == "2026-12-01"
    assert "description" in full

    bare = build_fields(row, "DST", [])
    assert bare == {"project": {"key": "DST"}, "summary": "First", "issuetype": {"name": "Task"}}


@responses.activate
def test_import_maps_partial_failures_back_to_rows(tmp_path):
    path = tmp_path / "in.json"
    issues = [{"key": f"S-{n}", "fields": {"summary": f"s{n}"}} for n in range(53)]
    issues[5]["fields"]["summary"] = ""
    path.write_text(json.dumps({"issues": issues}))
    rows = load_rows(path)

    # batch 1: 49 sent (row 5 skipped locally); Jira rejects the 3rd sent (row 2)
    first_batch = [i for i in range(50) if i != 5]
    responses.post(
        f"{BASE}/issue/bulk",
        json={
            "issues": [{"key": f"DST-{i}"} for i in first_batch if i != 2],
            "errors": [
                {"failedElementNumber": 2, "elementErrors": {"errors": {"summary": "too long"}}}
            ],
        },
        status=201,
    )
    responses.post(
        f"{BASE}/issue/bulk",
        json={"issues": [{"key": f"DST-{i}"} for i in range(50, 53)], "errors": []},
        status=201,
    )
    seen = []
    client = JiraClient("acme", "e", "t", sleep=lambda _: None)
    results = import_rows(client, rows, "DST", [], progress=lambda d, t: seen.append((d, t)))

    assert len(json.loads(responses.calls[0].request.body)["issueUpdates"]) == 49
    assert results[5].error == "no summary"
    assert results[2].error == "summary: too long"
    assert results[3].created_key == "DST-3"
    assert results[49].created_key == "DST-49"
    assert results[52].created_key == "DST-52"
    assert sum(1 for r in results if r.created_key) == 51
    assert seen == [(50, 53), (53, 53)]


def test_csv_headers_by_display_name_import_too(tmp_path):
    path = tmp_path / "named.csv"
    path.write_text("Key,Summary,Issue Type,Due date,Description\nS-1,Hello,Bug,2026-12-01,Text\n")
    row = load_rows(path)[0]
    assert (row.source_key, row.summary, row.issuetype, row.duedate) == (
        "S-1",
        "Hello",
        "Bug",
        "2026-12-01",
    )
    assert row.description == text_to_adf("Text")


def test_csv_with_wildcard_adds_returned_fields(tmp_path):
    plan = plan_fields(
        ["Epic=parent.summary", "summary", "*all"],
        [
            {"id": "summary", "name": "Summary"},
            {"id": "parent", "name": "Parent"},
        ],
    )
    issues = [{"key": "A-1", "fields": {"summary": "s", "parent": {"key": "A-0"}, "zeta": 1}}]
    assert [c.label for c in csv_columns(plan, issues)] == ["Epic", "summary", "parent", "zeta"]
