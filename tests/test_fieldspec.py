import csv

from jirio.exporter import csv_columns, write_csv
from jirio.fieldspec import Column, plan_fields, select, split_entry
from jirio.presets import RELEASE_FIELDS

KNOWN = [
    {"id": "summary", "key": "summary", "name": "Summary"},
    {"id": "issuetype", "key": "issuetype", "name": "Issue Type"},
    {"id": "status", "key": "status", "name": "Status"},
    {"id": "created", "key": "created", "name": "Created"},
    {"id": "parent", "key": "parent", "name": "Parent"},
    {"id": "fixVersions", "key": "fixVersions", "name": "Fix versions"},
    {"id": "description", "key": "description", "name": "Description"},
    {"id": "customfield_10016", "key": "customfield_10016", "name": "Story Points"},
    {"id": "customfield_10100", "key": "customfield_10100", "name": "Story"},
    {"id": "customfield_10101", "key": "customfield_10101", "name": "Expected"},
    {"id": "customfield_10102", "key": "customfield_10102", "name": "Expected"},
]


def test_split_entry():
    assert split_entry("Epic Type = parent.issuetype.name") == (
        "Epic Type",
        "parent.issuetype.name",
    )
    assert split_entry("summary") == (None, "summary")
    assert split_entry("=summary") == (None, "=summary")


def test_release_plan():
    plan = plan_fields(RELEASE_FIELDS, KNOWN)
    # roots only, each once, names resolved to ids
    assert plan.request == [
        "summary",
        "issuetype",
        "status",
        "created",
        "parent",
        "fixVersions",
        "customfield_10016",
        "description",
        "customfield_10100",
    ]
    labels = [c.label for c in plan.columns]
    assert labels[6:10] == ["Epic", "Epic Type", "Story Points", "Description"]
    assert plan.columns[7] == Column("Epic Type", "parent", ("issuetype", "name"))
    skipped = "; ".join(plan.skipped)
    assert "Technical Analysis (not on this Jira site)" in skipped
    assert "Expected (ambiguous, use one of customfield_10101, customfield_10102)" in skipped
    assert not plan.wildcard


def test_passthrough_entries_are_requested_without_columns():
    plan = plan_fields(["*navigable", "-description", "summary"], KNOWN)
    assert plan.request == ["*navigable", "-description", "summary"]
    assert [c.label for c in plan.columns] == ["summary"]
    assert plan.wildcard


PARENT = {
    "id": "1",
    "key": "DECT-1",
    "fields": {"summary": "Checkout epic", "issuetype": {"name": "Epic"}},
}


def test_select():
    assert select(PARENT, ("summary",)) == "Checkout epic"  # via "fields"
    assert select(PARENT, ("issuetype", "name")) == "Epic"
    assert select(PARENT, ("key",)) == "DECT-1"
    assert select([{"name": "1.0"}, {"name": "1.1"}, {}], ("name",)) == ["1.0", "1.1"]
    assert select(None, ("summary",)) is None
    assert select("text", ("x",)) is None
    assert select(PARENT, ()) is PARENT


def test_release_csv(tmp_path):
    plan = plan_fields(RELEASE_FIELDS, KNOWN)
    issues = [
        {
            "key": "DECT-2",
            "fields": {
                "summary": "Pay by card",
                "issuetype": {"name": "Story"},
                "status": {"name": "Done"},
                "parent": PARENT,
                "fixVersions": [{"name": "1.0"}, {"name": "1.1"}],
                "customfield_10016": 5.0,
            },
        }
    ]
    path = tmp_path / "release.csv"
    write_csv(path, issues, csv_columns(plan, issues))
    with open(path, encoding="utf-8-sig", newline="") as f:
        row = next(csv.DictReader(f))
    assert row["key"] == "DECT-2"
    assert row["parent"] == "DECT-1"
    assert row["Epic"] == "Checkout epic"
    assert row["Epic Type"] == "Epic"
    assert row["fixVersions"] == "1.0; 1.1"
    assert row["Story Points"] == "5.0"
    assert row["Description"] == ""
