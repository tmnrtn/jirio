import json

import pytest
import responses

from jirio.client import JiraClient, JiraError, normalise_site

BASE = "https://acme.atlassian.net/rest/api/3"


def client():
    return JiraClient("acme", "me@example.com", "tok", sleep=lambda _: None)


@pytest.mark.parametrize(
    "given",
    ["acme", "acme.atlassian.net", "https://acme.atlassian.net/", " acme "],
)
def test_normalise_site(given):
    assert normalise_site(given) == "https://acme.atlassian.net"


def test_normalise_site_keeps_custom_domain():
    assert normalise_site("https://jira.example.com") == "https://jira.example.com"


@responses.activate
def test_search_follows_next_page_token():
    responses.post(
        f"{BASE}/search/jql",
        json={"issues": [{"key": "A-1"}, {"key": "A-2"}], "nextPageToken": "p2", "isLast": False},
    )
    responses.post(f"{BASE}/search/jql", json={"issues": [{"key": "A-3"}], "isLast": True})

    keys = [i["key"] for i in client().search("project = A", ["summary"], page_size=2)]

    assert keys == ["A-1", "A-2", "A-3"]
    second = json.loads(responses.calls[1].request.body)
    assert second["nextPageToken"] == "p2"
    assert second["fields"] == ["summary"]


@responses.activate
def test_sends_basic_auth():
    responses.get(f"{BASE}/myself", json={"displayName": "Me"})
    client().myself()
    assert responses.calls[0].request.headers["Authorization"].startswith("Basic ")


@responses.activate
def test_retries_after_rate_limit():
    responses.get(f"{BASE}/myself", status=429, headers={"Retry-After": "1"})
    responses.get(f"{BASE}/myself", json={"displayName": "Me"})
    assert client().myself()["displayName"] == "Me"
    assert len(responses.calls) == 2


@responses.activate
def test_auth_failure_is_explained():
    responses.get(f"{BASE}/myself", status=401)
    jira = client()
    with pytest.raises(JiraError, match="API token"):
        jira.myself()


@responses.activate
def test_error_messages_are_surfaced():
    responses.post(
        f"{BASE}/search/jql",
        status=400,
        json={"errorMessages": ["The value 'NOPE' does not exist for the field 'project'."]},
    )
    issues = client().search("project = NOPE", ["summary"])  # a generator: nothing sent yet
    with pytest.raises(JiraError, match="NOPE"):
        list(issues)


@responses.activate
def test_bulk_create_reads_errors_from_a_400():
    # Jira answers 400 when every issue in the batch fails
    responses.post(
        f"{BASE}/issue/bulk",
        status=400,
        json={
            "issues": [],
            "errors": [
                {
                    "status": 400,
                    "failedElementNumber": 0,
                    "elementErrors": {"errors": {"priority": "Field cannot be set"}},
                }
            ],
        },
    )
    created, errors = client().bulk_create([{"summary": "x"}])
    assert created == []
    assert errors[0]["failedElementNumber"] == 0


def test_bulk_create_rejects_oversized_batches():
    jira, batch = client(), [{}] * 51
    with pytest.raises(ValueError):
        jira.bulk_create(batch)
