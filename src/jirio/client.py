"""Minimal Jira Cloud REST v3 client using basic auth (email + API token)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import requests

BULK_CREATE_LIMIT = 50  # Jira's cap on issues per /issue/bulk request
BULK_FETCH_LIMIT = 100  # and per /issue/bulkfetch request
SEARCH_PAGE_SIZE = 100


class JiraError(Exception):
    def __init__(self, message: str, status: int | None = None, field_errors: dict | None = None):
        super().__init__(message)
        self.status = status
        self.field_errors = field_errors or {}  # Jira's per-field messages, by field id


def normalise_site(site: str) -> str:
    """Accept 'acme', 'acme.atlassian.net' or a full URL; return 'https://host'."""
    site = site.strip().rstrip("/")
    if not site:
        raise ValueError("Jira site is required")
    if "://" not in site:
        if "." not in site:
            site = f"{site}.atlassian.net"
        site = f"https://{site}"
    return site


def _error_text(resp: requests.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:500] or resp.reason
    parts = list(body.get("errorMessages") or [])
    parts += [f"{k}: {v}" for k, v in (body.get("errors") or {}).items()]
    return "; ".join(parts) or resp.reason


def _raise_for(resp: requests.Response) -> None:
    if resp.status_code == 401:
        raise JiraError("Authentication failed: check the email and API token", 401)
    if resp.status_code == 403:
        raise JiraError(f"Permission denied: {_error_text(resp)}", 403)
    if not resp.ok:
        try:
            errors = resp.json().get("errors") or {}
        except (ValueError, AttributeError):
            errors = {}
        raise JiraError(f"{resp.status_code} {_error_text(resp)}", resp.status_code, errors)


class JiraClient:
    def __init__(
        self,
        site: str,
        email: str,
        token: str,
        session: requests.Session | None = None,
        max_retries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base = normalise_site(site)
        self.session = session or requests.Session()
        self.session.auth = (email, token)
        self.session.headers.update({"Accept": "application/json"})
        self.max_retries = max_retries
        self._sleep = sleep

    def _send(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        """Send a request, backing off and retrying while Jira rate-limits (429)."""
        url = f"{self.base}/rest/api/3/{path.lstrip('/')}"
        for attempt in range(self.max_retries + 1):
            resp = self.session.request(method, url, timeout=60, **kwargs)
            if resp.status_code != 429 or attempt == self.max_retries:
                return resp
            self._sleep(float(resp.headers.get("Retry-After", 2**attempt)))
        raise AssertionError("unreachable")

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = self._send(method, path, **kwargs)
        _raise_for(resp)
        return resp.json() if resp.content else None

    def myself(self) -> dict:
        return self._request("GET", "myself")

    def fields(self) -> list[dict]:
        """All fields, including custom ones; used to map names to ids."""
        return self._request("GET", "field")

    def search(
        self, jql: str, fields: list[str], page_size: int = SEARCH_PAGE_SIZE
    ) -> Iterator[dict]:
        """Yield every issue matching the JQL, following nextPageToken pages."""
        token: str | None = None
        while True:
            body: dict[str, Any] = {"jql": jql, "fields": fields, "maxResults": page_size}
            if token:
                body["nextPageToken"] = token
            page = self._request("POST", "search/jql", json=body)
            yield from page.get("issues", [])
            token = page.get("nextPageToken")
            if page.get("isLast", True) or not token:
                return

    def count(self, jql: str) -> int:
        return self._request("POST", "search/approximate-count", json={"jql": jql})["count"]

    def bulk_create(self, issue_fields: list[dict]) -> tuple[list[dict], list[dict]]:
        """Create up to 50 issues. Returns (created, errors) as Jira reports them;
        each error carries failedElementNumber, the index into issue_fields."""
        if len(issue_fields) > BULK_CREATE_LIMIT:
            raise ValueError(f"at most {BULK_CREATE_LIMIT} issues per bulk request")
        body = {"issueUpdates": [{"fields": f} for f in issue_fields]}
        resp = self._send("POST", "issue/bulk", json=body)
        # When every issue in the batch fails Jira answers 400, but the body
        # still carries the per-issue errors, so read them rather than raising.
        if resp.status_code == 400:
            try:
                result = resp.json()
            except ValueError:
                result = {}
            if isinstance(result.get("errors"), list) and result["errors"]:
                return result.get("issues", []), result["errors"]
        _raise_for(resp)
        result = resp.json()
        return result.get("issues", []), result.get("errors", [])

    def bulk_fetch(self, keys: list[str], fields: list[str]) -> tuple[list[dict], list[str]]:
        """Up to 100 issues by key. Returns (issues, errors): a key that doesn't
        exist or isn't visible lands in errors rather than failing the batch."""
        if len(keys) > BULK_FETCH_LIMIT:
            raise ValueError(f"at most {BULK_FETCH_LIMIT} issues per bulk fetch")
        result = self._request(
            "POST", "issue/bulkfetch", json={"issueIdsOrKeys": keys, "fields": fields}
        )
        return result.get("issues", []), list(result.get("issueErrors") or [])

    def issue(self, key: str, fields: list[str]) -> dict:
        return self._request("GET", f"issue/{key}", params={"fields": ",".join(fields)})

    def changelog(self, key: str, page_size: int = 100) -> Iterator[dict]:
        """Yield the issue's changelog a page at a time, oldest entries first.
        Each page has values (history entries) and total."""
        start = 0
        while True:
            page = self._request(
                "GET", f"issue/{key}/changelog", params={"startAt": start, "maxResults": page_size}
            )
            yield page
            values = page.get("values") or []
            start += len(values)
            if page.get("isLast", start >= (page.get("total") or 0)) or not values:
                return

    def edit_issue(self, key: str, fields: dict) -> None:
        self._request("PUT", f"issue/{key}", json={"fields": fields})

    def editmeta(self, key: str) -> dict:
        """The fields this issue's edit screen allows, with schema and allowed values."""
        return self._request("GET", f"issue/{key}/editmeta").get("fields", {})

    def _paged_list(self, path: str, keys: tuple[str, ...], page_size: int = 50) -> list[dict]:
        """Every item of a startAt-paged list, whichever key (of keys) holds it."""
        items: list[dict] = []
        while True:
            page = self._request(
                "GET", path, params={"startAt": len(items), "maxResults": page_size}
            )
            chunk = next((page[k] for k in keys if isinstance(page.get(k), list)), [])
            items += chunk
            total = page.get("total")
            if not chunk or (len(items) >= total if total is not None else len(chunk) < page_size):
                return items

    def create_issue_types(self, project: str) -> list[dict]:
        """The issue types that can be created in a project (id and name)."""
        return self._paged_list(f"issue/createmeta/{project}/issuetypes", ("issueTypes", "values"))

    def create_fields(self, project: str, issuetype_id: str) -> dict:
        """The fields on a project's create screen for one issue type, by field id,
        with schema and allowed values (the same shape as editmeta)."""
        items = self._paged_list(
            f"issue/createmeta/{project}/issuetypes/{issuetype_id}", ("fields", "values")
        )
        return {f.get("fieldId") or f.get("key"): f for f in items}

    def transitions(self, key: str) -> list[dict]:
        return self._request("GET", f"issue/{key}/transitions").get("transitions", [])

    def transition(self, key: str, transition_id: str) -> None:
        self._request(
            "POST", f"issue/{key}/transitions", json={"transition": {"id": transition_id}}
        )

    def find_users(self, query: str) -> list[dict]:
        return self._request("GET", "user/search", params={"query": query, "maxResults": 20})
