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

- **Update** existing issues from the same files, matched on the `key`
  column: export, edit in Excel, re-import. jirio first fetches each issue and
  shows what would change (*will change: summary, labels*, *no change*,
  *skip: not found*), then asks before sending anything. Only changed fields
  are sent.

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

**Updating** covers summary, description, priority, labels, components and due
date (tick the ones to apply). A **blank cell means "no change"**, so a sheet
with gaps can't wipe data. To clear a field, do it in Jira. Labels in the file
replace the issue's labels; *Add label* adds to them. Description is compared
as plain text, so re-importing an unchanged CSV doesn't strip formatting.
Issue type and status can't be changed by an edit (they need a move or a
workflow transition). A key that doesn't exist, or that you can't see, is
skipped rather than created.

If a field isn't on the target project's create screen Jira rejects that issue;
the *Result* column shows why. Untick that field and import the failed rows again.

### Field lists

The export *Fields* box (and saved formats) take comma-separated entries:

| Entry | Meaning |
|---|---|
| `summary`, `Story Points` | a field, by id or display name |
| `parent.summary`, `fixVersions.name` | a path into a linked entity; lists map to every element |
| `Epic Type=parent.issuetype.name` | the same, with the CSV column named `Epic Type` |
| `*all`, `*navigable`, `-description` | Jira's own syntax, passed through |

Only the root of a path is requested, since Jira returns the whole linked
object. A field the site doesn't have, or a display name shared by two
fields, is left out with a note in the log instead of failing the export.
Paths and labels only shape CSV columns: JSON always holds the raw fields.

A first run comes with a **Release** format (CSV): summary, type, status,
created, parent, fix versions, `Epic=parent.summary`,
`Epic Type=parent.issuetype.name`, Story Points, then the narrative fields
Description, Story, Acceptance Criteria - Story, Technical Analysis, Steps to
reproduce/or scenario, Expected, Actual.

CSV columns are headed by the entry as typed (or its label), with list values
joined by `; `. On import, headers match loosely (`Issue Type` = `issuetype`).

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
`POST /rest/api/3/search/approximate-count`, `POST /rest/api/3/issue/bulk`,
`POST /rest/api/3/issue/bulkfetch`, `PUT /rest/api/3/issue/{key}`.
