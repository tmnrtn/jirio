# jirio

A small desktop app for exporting and importing Jira Cloud issues, using your
email address and an [Atlassian API token](https://id.atlassian.com/manage-profile/security/api-tokens).

- **Export** the issues matching a JQL query to **JSON** (lossless; rich text
  kept as Atlassian Document Format) or **CSV** (opens in Excel; rich text
  flattened to plain text). **Choose…** lists every field on your site,
  system and custom, with its id and type. Filter it, pick fields and set
  their order (that's the CSV column order).
- **Saved formats** keep a named field list plus JSON/CSV choice, so a
  regular export is one click. The JQL isn't saved, so one format works for
  any query. Custom fields are saved by name when the name is unique, so a
  format also carries over to another Jira site.
- **Import** a jirio JSON or CSV file into a project: each row becomes a new
  issue, created in batches of 50. Preview the rows first, pick which fields to
  copy, and optionally tag every created issue with a label so you can find
  (or bulk-delete) them later.

The token is stored only if you tick *Remember token*, and then in the OS
credential store (Windows Credential Manager, macOS Keychain, Secret Service
on Linux), never in a settings file.

## Running

Download a build from [Releases](../../releases) (Windows `.exe`, macOS `.app`,
Linux binary), or run from source:

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"     # Windows: .venv\Scripts\pip
.venv/bin/jirio                        # or: python -m jirio
```

## What gets imported

| Field | Copied? | Notes |
|---|---|---|
| Summary | always | rows without one are skipped |
| Issue type | optional | by name; falls back to `Task` if unchecked or empty |
| Description | optional | JSON keeps formatting; CSV text becomes plain paragraphs |
| Priority, components | optional | by name; must exist in the target project |
| Labels | optional | spaces become `_` (Jira labels can't contain spaces) |
| Due date | optional | |
| Status, assignee, reporter, created/updated, comments, attachments, links, custom fields | no | not settable on create, or tied to the source site's accounts |

If a field isn't on the target project's create screen Jira rejects that issue;
the *Result* column shows why. Untick that field and import the failed rows again.

CSV columns are field ids (`summary`, `customfield_10016`, …) with list values
joined by `; `. The export *Fields* box accepts ids or display names
(`Story Points`), or `*all`.

## Development

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest
```

Tests mock the Jira API with `responses`; the GUI smoke test runs headless
(`QT_QPA_PLATFORM=offscreen`). CI runs both on every push and PR.

**Releases:** push a `v*` tag (e.g. `git tag v0.1.0 && git push origin v0.1.0`)
and `.github/workflows/build.yml` builds single-file PyInstaller binaries on
Windows, macOS and Linux and attaches them to a GitHub release. Run it by hand
from the Actions tab to get the binaries as artifacts without releasing. The
builds are unsigned, so Windows SmartScreen and macOS Gatekeeper will warn on
first launch (macOS: right-click → Open).

Jira endpoints used: `GET /rest/api/3/myself`, `GET /rest/api/3/field`,
`POST /rest/api/3/search/jql` (token-paged search),
`POST /rest/api/3/search/approximate-count`, `POST /rest/api/3/issue/bulk`.
