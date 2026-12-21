# jirio

A small desktop app for exporting and importing Jira Cloud issues, using your
email address and an [Atlassian API token](https://id.atlassian.com/manage-profile/security/api-tokens).

- **Export** the issues matching a JQL query to **JSON** (lossless; rich text
  kept as Atlassian Document Format) or **CSV** (opens in Excel; rich text
  flattened to plain text). jirio counts the matches as you type and shows
  the first issue as it will be written. **Choose fields…** lists every field
  on your site, system and custom, with its id and type. Filter it, pick
  fields and set their order (that's the CSV column order).
- **Saved formats** keep a named field list plus JSON/CSV choice, so a
  regular export is one click on its chip. The JQL isn't saved, so one format works for
  any query. Custom fields are saved by name when the name is unique, so a
  format also carries over to another Jira site.
- **Import** a jirio JSON or CSV file into a project: each row becomes a new
  issue, created in batches of 50. Preview the rows first, pick which fields to
  copy (parent and custom fields included), and optionally tag every created
  issue with a label so you can find (or bulk-delete) them later.

- **Update** existing issues from the same files, matched on the `key`
  column: export, edit in Excel, re-import. Any column that names a field
  (by id or display name) can update it, and a `status` column moves issues
  through their workflow. jirio first reads each issue and shows what would
  change, row by row, then asks before sending anything.


- **History** shows an issue's change history: who changed which field, when,
  and a diff of each change, side by side or unified, with the changed words
  highlighted. Select several edits to one field to see the net change.

## The window

jirio shares its look with confluio, its sister app for Confluence:
the same colours, type, controls and layout, in light and dark.

- **Connect** comes first, until a connection works. After that the
  connection is a chip in the header: click it to change site or account.
- **Export**, **Import** and **History** are the header's three tabs
  (Ctrl+1, 2, 3).
- Each of Export and Import has one main action, in a footer that says what
  it will do (*Export 42 issues as CSV…*, *Update 3 issues…*). Ctrl+Enter
  presses it. Creating and updating ask in the footer first; Escape backs out.
- Results show on the row they belong to. Everything jirio does is also
  written to **Activity** (Ctrl+L), whose button counts warnings and errors
  you haven't seen.

The token is stored only if you tick *Remember the token*, and then in the OS
credential store (Windows Credential Manager, macOS Keychain, Secret Service
on Linux), never in a settings file.

## Running

From [Releases](../../releases):

| File | |
|---|---|
| `jirio-setup-<version>.exe` | **Windows installer.** Installs for you only (no admin rights needed), adds a Start Menu shortcut, optionally a desktop one, and an uninstaller in *Settings → Apps*. Installing a newer version upgrades in place. |
| `jirio-portable-<version>.exe` | Windows, single file, nothing to install (slower to start). |
| `jirio-<version>.dmg` | macOS (Apple Silicon): open it and drag jirio to Applications. |
| `jirio-linux-<version>` | Linux, single file. |

The builds are unsigned, so Windows SmartScreen ("More info → Run anyway")
and macOS Gatekeeper (right-click the app → Open) warn on first launch.

Or run from source:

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
| Other fields | optional, per column | parent, fix versions, story points, rich-text and select custom fields: any column that names a field on the project's create screen for the row's issue type |
| Comments, attachments, links | no | |

*Other columns in the file* lists every other column. Values are converted the
same way as in an update (see the table under *What gets updated*): parent by
key, versions and options by name, rich text from JSON kept as is. Status,
people (assignee, reporter) and dates start unticked, since they can't be set
on create or refer to the source site.

jirio reads the create screen once per issue type. A column no screen has is
reported once in Activity; a value that can't be applied to one issue (an
unknown version, a field missing from that type's screen) is left off and
shown under *not applied* in the *Result* column, and the issue is still
created.

If a field isn't on the target project's create screen Jira rejects that issue;
the *Result* column shows why. Untick that field and import the failed rows again.

## What gets updated

Choose *Update the issues they came from*, tick the file's columns to use
under *Columns to update*, then *Preview changes*. For each row, jirio
compares every ticked column with the issue's current value and sends only real
changes. Before anything is sent, the *Result* column shows *will change:
Story Points, Assignee; status → Done*, *no change*, or *skip: not found*,
plus any values it can't apply and why.

| Field type | Cell value |
|---|---|
| Text, number, date, date-time | as is (`2026-12-01`, `2026-12-01T09:30`, naive times are local) |
| Rich text (description, environment, paragraph custom fields) | from CSV: plain text, compared as text, so an unchanged round trip keeps the formatting. From JSON: the full rich text, so formatting-only edits count as changes |
| Select list, multi-select, priority, resolution | by name, any case; checked against the allowed values |
| Labels, multi-value text | `a; b` |
| Components, fix/affects versions | by name; must already exist |
| User pickers (assignee, reporter, custom) | display name or email, which must match exactly one user; JSON exports carry the account id |
| Parent | the parent's key |
| Sprint | the sprint id (JSON exports carry it; names aren't looked up) |
| Status | the target status name, applied through a workflow transition |

Rules:

- **A blank cell means "no change"**, so a sheet with gaps can't wipe data.
  To clear a field, do it in Jira.
- **Labels and multi-value cells replace** the field's values; *Add label*
  adds to them.
- **Only fields on the issue's edit screen** can change. jirio asks Jira once
  per project and issue type.
- **Status** changes only if a transition to that status exists from the
  current one. Edits go first, then the transition. A transition with its own
  required screen fields fails and is reported.
- **Not written back:** columns that aren't fields, such as labelled paths
  (`Epic=parent.summary`); read-only fields (created, updated); issue type
  (needs a move); and field types jirio doesn't handle yet (cascading
  selects, Teams). These appear in Activity or the *Result* column.
- **Rich text from JSON is checked before sending.** A lone node where Jira
  wants a list (`"content": {...}` instead of `[{...}]`) is repaired. Other
  structural errors skip that field, with the reason, rather than the issue.
- If Jira still rejects specific fields, jirio retries the issue without them
  and lists them under *not applied*.
- Unknown and repeated keys are skipped, never created. One failed issue
  doesn't stop the rest.

## Change history

On the *History* tab, enter an issue key and *Show history*. Every change
Jira recorded is listed newest first (*Field*, *Change*, *Who and when*), beside
the diff, and the field box narrows the list to one field. Select a change to
see its diff:

- **Side by side** (before left, after right) or **Unified** (`−` and `+`
  lines), with line numbers. Within an edited line, only the words that
  changed are highlighted.
- Unchanged stretches are folded to three lines either side of each change;
  tick *Unchanged lines* to see the whole text.
- **Select several rows** (Ctrl/Shift-click) to see each field's net change,
  from before the earliest selected edit to after the latest. Pick one field
  in *Field*, select all, and you see how it changed over the issue's life.
- On the *Import* tab, **double-click a row** to open the history of the
  issue it created or updated, to check exactly what changed.

Values are as Jira records them in the changelog: rich text such as the
description is wiki markup, and people and options are display names.
Comments aren't part of the changelog, so their edits don't appear.

## Export field lists

The export's fields (and saved formats) are comma-separated entries. They
show as chips in order; *Edit as text* shows the list to type into:

| Entry | Meaning |
|---|---|
| `summary`, `Story Points` | a field, by id or display name |
| `parent.summary`, `fixVersions.name` | a path into a linked entity; lists map to every element |
| `Epic Type=parent.issuetype.name` | the same, with the CSV column named `Epic Type` |
| `*all`, `*navigable`, `-description` | Jira's own syntax, passed through |

Only the root of a path is requested, since Jira returns the whole linked
object. A field the site doesn't have, or a display name shared by two
fields, is left out with a note under the fields instead of failing the export.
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

**SonarQube:** every push to main is analysed, with test coverage, on the
self-hosted server (`sq.tmnrtn.com`, project `tmnrtn_jirio`) by
`.github/workflows/sonarqube.yml`. It runs `scripts/sonar.sh`, which you can
also run locally: `op run --env-file sonar.env -- scripts/sonar.sh`.

**Releases:** bump the version in `pyproject.toml` and `src/jirio/__init__.py`,
then push a `v*` tag. `.github/workflows/build.yml` builds on Windows, macOS and
Linux with PyInstaller. On Windows it compiles the installer from
`installer/jirio.iss` (Inno Setup), installs it silently, checks jirio starts,
and uninstalls it. Then it attaches everything to a GitHub release. Run the
workflow by hand from the Actions tab to get the files as artifacts without
releasing.

Jira endpoints used: `GET /rest/api/3/myself`, `GET /rest/api/3/field`,
`POST /rest/api/3/search/jql` (token-paged search),
`POST /rest/api/3/search/approximate-count`, `POST /rest/api/3/issue/bulk`,
`GET /rest/api/3/issue/createmeta/{project}/issuetypes[/{id}]`,
`POST /rest/api/3/issue/bulkfetch`, `PUT /rest/api/3/issue/{key}`,
`GET /rest/api/3/issue/{key}/editmeta`, `GET|POST /rest/api/3/issue/{key}/transitions`,
`GET /rest/api/3/user/search`, `GET /rest/api/3/issue/{key}`,
`GET /rest/api/3/issue/{key}/changelog`.

## Licence

[MIT](LICENSE).
