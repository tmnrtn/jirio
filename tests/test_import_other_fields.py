import json

import responses

from jirio.adf import text_to_adf
from jirio.client import JiraClient
from jirio.importer import import_rows, load_rows, other_columns, ticked_by_default

BASE = "https://acme.atlassian.net/rest/api/3"

KNOWN = [
    {"id": "summary", "name": "Summary"},
    {"id": "issuetype", "name": "Issue Type"},
    {"id": "parent", "name": "Parent"},
    {"id": "status", "name": "Status"},
    {"id": "fixVersions", "name": "Fix versions"},
    {"id": "customfield_10026", "name": "Story Points"},
    {"id": "customfield_10044", "name": "Technical Analysis"},
    {"id": "customfield_10212", "name": "Steps to reproduce"},
]

TEXTAREA = {
    "type": "string",
    "custom": "com.atlassian.jira.plugin.system.customfieldtypes:textarea",
}


def screen(*extra):
    fields = [
        {"fieldId": "summary", "name": "Summary", "schema": {"type": "string"}},
        {
            "fieldId": "parent",
            "name": "Parent",
            "schema": {"type": "issuelink", "system": "parent"},
        },
        {"fieldId": "customfield_10026", "name": "Story Points", "schema": {"type": "number"}},
        {"fieldId": "customfield_10044", "name": "Technical Analysis", "schema": TEXTAREA},
        {
            "fieldId": "fixVersions",
            "name": "Fix versions",
            "schema": {"type": "array", "items": "version"},
            "allowedValues": [{"name": "v19"}],
        },
        *extra,
    ]
    return {"startAt": 0, "maxResults": 50, "total": len(fields), "fields": fields}


ANALYSIS = text_to_adf("Read every page\nof the listing")


def write(tmp_path, issues):
    path = tmp_path / "in.json"
    path.write_text(json.dumps({"issues": issues}))
    return load_rows(path)


def mock_site(bug_extra=()):
    responses.get(f"{BASE}/field", json=KNOWN)
    responses.get(
        f"{BASE}/issue/createmeta/DST/issuetypes",
        json={"total": 2, "issueTypes": [{"id": "1", "name": "Bug"}, {"id": "2", "name": "Story"}]},
    )
    responses.get(
        f"{BASE}/issue/createmeta/DST/issuetypes/1",
        json=screen(
            {"fieldId": "customfield_10212", "name": "Steps to reproduce", "schema": TEXTAREA},
            *bug_extra,
        ),
    )
    responses.get(f"{BASE}/issue/createmeta/DST/issuetypes/2", json=screen())
    responses.post(
        f"{BASE}/issue/bulk", json={"issues": [{"key": "DST-1"}, {"key": "DST-2"}]}, status=201
    )


def sent(n=0):
    bodies = [c for c in responses.calls if c.request.url.endswith("/issue/bulk")]
    return json.loads(bodies[-1].request.body)["issueUpdates"][n]["fields"]


@responses.activate
def test_other_fields_are_converted_for_the_create_screen(tmp_path):
    mock_site()
    rows = write(
        tmp_path,
        [
            {
                "fields": {
                    "summary": "Bug one",
                    "issuetype": {"id": "1", "name": "Bug"},
                    "parent": {"id": "9", "key": "dst-100"},
                    "customfield_10026": 3.0,
                    "customfield_10044": ANALYSIS,
                    "customfield_10212": text_to_adf("Open a case"),
                    "fixVersions": [{"name": "V19"}],
                    "status": {"name": "Done"},
                }
            },
            {
                "fields": {
                    "summary": "Story two",
                    "issuetype": {"name": "Story"},
                    "parent": "DST-100",
                    "customfield_10044": None,
                    "customfield_10212": text_to_adf("only on bugs"),
                }
            },
        ],
    )
    headers = [h for h in other_columns(rows) if ticked_by_default(h)]
    assert "status" not in headers
    assert "parent" in headers

    ignored: list[str] = []
    client = JiraClient("acme", "e", "t", sleep=lambda _: None)
    results = import_rows(client, rows, "DST", ["issuetype"], other_fields=headers, ignored=ignored)

    bug = sent(0)
    assert bug["parent"] == {"key": "DST-100"}
    assert bug["customfield_10026"] == 3.0
    assert bug["customfield_10044"] == ANALYSIS  # rich text kept as ADF
    assert bug["customfield_10212"] == text_to_adf("Open a case")
    assert bug["fixVersions"] == [{"name": "v19"}]  # matched to the allowed value
    story = sent(1)
    assert story["parent"] == {"key": "DST-100"}
    assert "customfield_10044" not in story  # blank: left alone
    assert "customfield_10212" not in story
    assert results[1].notes == ["customfield_10212 (not on the Story create screen)"]
    assert results[0].notes == []
    assert [r.created_key for r in results] == ["DST-1", "DST-2"]
    assert ignored == []


@responses.activate
def test_columns_that_cant_be_used_are_reported_once(tmp_path):
    mock_site()
    rows = write(
        tmp_path,
        [
            {"fields": {"summary": "a", "issuetype": {"name": "Bug"}, "status": "Done"}},
            {"fields": {"summary": "b", "issuetype": {"name": "Bug"}, "status": "Done"}},
        ],
    )
    ignored: list[str] = []
    client = JiraClient("acme", "e", "t", sleep=lambda _: None)
    results = import_rows(
        client,
        rows,
        "DST",
        ["issuetype"],
        other_fields=["status", "Epic", "Story Points"],
        ignored=ignored,
    )
    assert ignored == ["Epic (not a field)", "status (not on the create screen)"]
    assert all(r.notes == [] for r in results)
    assert "status" not in sent(0)


@responses.activate
def test_bad_values_and_unknown_issue_types_become_notes(tmp_path):
    mock_site()
    rows = write(
        tmp_path,
        [
            {"fields": {"summary": "a", "issuetype": {"name": "Bug"}, "fixVersions": ["v99"]}},
            {"fields": {"summary": "b", "issuetype": {"name": "Epic"}, "parent": "DST-1"}},
        ],
    )
    client = JiraClient("acme", "e", "t", sleep=lambda _: None)
    results = import_rows(
        client, rows, "DST", ["issuetype"], other_fields=["fixVersions", "parent"]
    )
    assert results[0].notes == ["fixVersions (no version 'v99')"]
    assert results[1].notes == ["no issue type 'Epic' in DST"]
    assert "fixVersions" not in sent(0)
    assert results[0].describe() == "DST-1; not applied: fixVersions (no version 'v99')"


@responses.activate
def test_no_other_fields_means_no_extra_requests(tmp_path):
    rows = write(tmp_path, [{"fields": {"summary": "a", "parent": "X-1"}}])
    responses.post(f"{BASE}/issue/bulk", json={"issues": [{"key": "DST-1"}]}, status=201)
    client = JiraClient("acme", "e", "t", sleep=lambda _: None)
    import_rows(client, rows, "DST", [])
    assert len(responses.calls) == 1
    assert "parent" not in sent(0)


@responses.activate
def test_create_fields_follows_pages():
    url = f"{BASE}/issue/createmeta/DST/issuetypes/1"
    responses.get(url, json={"total": 3, "fields": [{"fieldId": "a"}, {"fieldId": "b"}]})
    responses.get(url, json={"total": 3, "fields": [{"key": "c"}]})
    client = JiraClient("acme", "e", "t", sleep=lambda _: None)
    assert list(client.create_fields("DST", "1")) == ["a", "b", "c"]
    assert "startAt=2" in responses.calls[1].request.url


def test_default_ticks():
    assert ticked_by_default("parent")
    assert ticked_by_default("customfield_10044")
    assert not ticked_by_default("Status")
    assert not ticked_by_default("assignee")
