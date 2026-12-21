"""An issue's change history (Jira's changelog), and diffs of what changed.

Jira records each edit as a history entry (who, when) holding one item per
field changed, with the old and new value as display strings. Rich text such as
the description arrives as the whole field's text before and after, so a diff
is the only readable way to see what an edit did.
"""

from __future__ import annotations

import difflib
import html
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from .adf import expand_adf_macros
from .client import JiraClient

CHANGELOG_PAGE_SIZE = 100
CONTEXT_LINES = 3  # unchanged lines kept around each change when folding
SHORT_VALUE = 60  # values longer than this, or multi-line, are summarised in lists
# Comparing two lines word by word costs about len(old) x len(new): a few
# tenths of a second at this length, minutes at 30,000 characters. Longer
# changed lines are shown whole, as a removed line and an added one.
WORD_DIFF_MAX = 5000


@dataclass
class Change:
    """One field changed by one history entry."""

    history_id: str
    when: str  # Jira's timestamp, e.g. 2026-11-20T10:15:30.123+0000
    author: str
    field: str  # display name, as Jira records it
    old: str
    new: str

    @property
    def when_local(self) -> str:
        return format_time(self.when)

    def summary(self) -> str:
        """A one-line description for a list of changes."""
        if _is_short(self.old) and _is_short(self.new):
            if not self.old:
                return f"set to {self.new}"
            if not self.new:
                return f"cleared (was {self.old})"
            return f"{self.old} → {self.new}"
        added, removed = line_counts(self.old, self.new)
        if not self.old:
            return f"set ({added} lines)"
        if not self.new:
            return f"cleared ({removed} lines)"
        return f"edited (+{added} −{removed} lines)"


def _is_short(value: str) -> bool:
    return "\n" not in value and len(value) <= SHORT_VALUE


def _parse_time(stamp: str) -> datetime | None:
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(stamp, fmt)
        except ValueError:
            continue
    return None


def _sort_key(stamp: str) -> datetime:
    return _parse_time(stamp) or datetime.min.replace(tzinfo=timezone.utc)


def format_time(stamp: str) -> str:
    """Jira's timestamp in local time, to the minute; unparseable ones as given."""
    parsed = _parse_time(stamp)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M") if parsed else stamp


def _value(item: dict, side: str) -> str:
    """The readable value: fromString/toString, falling back to the raw id.
    Rich content Jira kept as ADF JSON (tables, panels) becomes text."""
    text = item.get(f"{side}String")
    if text is None:
        text = item.get(side)
    return "" if text is None else expand_adf_macros(str(text).replace("\r\n", "\n"))


def parse_changelog(histories: list[dict]) -> list[Change]:
    """Flatten history entries into one Change per field, oldest first."""
    changes = []
    for entry in histories:
        author = (entry.get("author") or {}).get("displayName") or "(unknown)"
        for item in entry.get("items") or []:
            changes.append(
                Change(
                    history_id=str(entry.get("id", "")),
                    when=entry.get("created", ""),
                    author=author,
                    field=item.get("field") or item.get("fieldId") or "?",
                    old=_value(item, "from"),
                    new=_value(item, "to"),
                )
            )
    # Jira returns oldest first; sort anyway (stable, so items keep their order)
    changes.sort(key=lambda c: _sort_key(c.when))
    return changes


def fetch_history(
    client: JiraClient, key: str, progress: Callable[[int, int], None] | None = None
) -> tuple[dict, list[Change]]:
    """The issue (key and summary) and its whole changelog, oldest first."""
    issue = client.issue(key, ["summary"])
    histories: list[dict] = []
    for page in client.changelog(key, CHANGELOG_PAGE_SIZE):
        histories += page.get("values") or []
        if progress:
            progress(len(histories), page.get("total") or 0)
    return issue, parse_changelog(histories)


def net_changes(changes: list[Change]) -> list[tuple[str, str, str, list[Change]]]:
    """Merge changes per field: (field, earliest old, latest new, the changes),
    in order of each field's first appearance. Several edits to the
    description become one diff of where it started and ended up."""
    by_field: dict[str, list[Change]] = {}
    for change in sorted(changes, key=lambda c: _sort_key(c.when)):
        by_field.setdefault(change.field, []).append(change)
    return [(field, group[0].old, group[-1].new, group) for field, group in by_field.items()]


def line_counts(old: str, new: str) -> tuple[int, int]:
    """Lines added and removed going from old to new."""
    added = removed = 0
    a, b = _lines(old), _lines(new)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def _lines(text: str) -> list[str]:
    return text.split("\n") if text else []


# --- diff rendering -----------------------------------------------------------
#
# The output is HTML for Qt's rich-text widgets, which handle a subset of HTML 4
# and CSS: tables, background colours and white-space, no flexbox or classes
# on spans. So styles go inline.

_TOKEN = re.compile(r"\s+|\w+|[^\w\s]")

# The Failed and Done tints of the app's theme (theme.py), lines then words
LIGHT = {
    "del_line": "#FDECEA",
    "del_word": "#F6C9C4",
    "ins_line": "#E7F5EE",
    "ins_word": "#BDE5CF",
    "gutter": "#6B7480",
    "fold": "#F1F3F6",
    "rule": "#DFE2E7",
}
DARK = {
    "del_line": "#43201D",
    "del_word": "#7A2E28",
    "ins_line": "#16352A",
    "ins_word": "#24603F",
    "gutter": "#9AA3B0",
    "fold": "#272C34",
    "rule": "#313740",
}

# Jira's changelog names most system fields by id ("assignee", "duedate");
# show them as the field is labelled in Jira instead.
FIELD_NAMES = {
    "duedate": "Due date",
    "issuetype": "Issue Type",
    "timeestimate": "Remaining Estimate",
    "timeoriginalestimate": "Original Estimate",
    "timespent": "Time Spent",
    "issueparentassociation": "Parent",
    "resolutiondate": "Resolved",
    "environment": "Environment",
}


def field_label(name: str) -> str:
    """A changelog field name as people read it: 'assignee' -> 'Assignee'."""
    known = FIELD_NAMES.get(name.lower())
    if known:
        return known
    return name[:1].upper() + name[1:] if name.islower() else name


@dataclass
class _Row:
    kind: str  # equal, delete, insert, replace, fold
    old_no: int | None = None
    old: str = ""  # escaped HTML, word highlights included
    new_no: int | None = None
    new: str = ""
    folded: int = 0  # for kind == "fold": how many unchanged lines are hidden


def _words(old: str, new: str, colors: dict) -> tuple[str, str]:
    """Both sides of a changed line as HTML, with changed words highlighted."""
    a, b = _TOKEN.findall(old), _TOKEN.findall(new)
    left, right = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        old_part, new_part = html.escape("".join(a[i1:i2])), html.escape("".join(b[j1:j2]))
        if tag == "equal":
            left.append(old_part)
            right.append(new_part)
            continue
        if old_part:
            left.append(f'<span style="background-color:{colors["del_word"]}">{old_part}</span>')
        if new_part:
            right.append(f'<span style="background-color:{colors["ins_word"]}">{new_part}</span>')
    return "".join(left), "".join(right)


def _similar(a: str, b: str) -> bool:
    """Whether two lines are versions of one another (worth a word diff) rather
    than unrelated text that happens to sit at the same place."""
    if max(len(a), len(b)) > WORD_DIFF_MAX:
        return False
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return matcher.quick_ratio() >= 0.4 and matcher.ratio() >= 0.4


def diff_rows(old: str, new: str, context: int | None, colors: dict) -> list[_Row]:
    """Line-level diff, with word highlights inside lines that were edited and
    unchanged runs longer than 2 x context folded (context None keeps all)."""
    a, b = _lines(old), _lines(new)
    rows: list[_Row] = []
    opcodes = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    for n, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            first, last = n == 0, n == len(opcodes) - 1
            rows.extend(_equal_rows(a, i1, i2, j1, context, first, last))
        else:
            rows.extend(_changed_rows(a[i1:i2], b[j1:j2], i1, j1, colors))
    return rows


def _equal_rows(
    a: list[str], i1: int, i2: int, j1: int, context: int | None, first: bool, last: bool
) -> list[_Row]:
    """An unchanged run, folded down to its context when it's long."""
    rows: list[_Row] = []
    count = i2 - i1
    keep = range(count)
    if context is not None:
        head = 0 if first else context  # context after the previous change
        tail = 0 if last else context  # and before the next
        if count > head + tail + 1:  # folding hides at least two lines
            keep = [*range(head), *range(count - tail, count)]
    for k in range(count):
        if k in keep:
            text = html.escape(a[i1 + k])
            rows.append(_Row("equal", i1 + k + 1, text, j1 + k + 1, text))
        elif k == 0 or k - 1 in keep:
            rows.append(_Row("fold", folded=count - len(keep)))
    return rows


def _changed_rows(
    old_block: list[str], new_block: list[str], i1: int, j1: int, colors: dict
) -> list[_Row]:
    """A changed run, pairing lines that are versions of one another."""
    rows: list[_Row] = []
    for k in range(max(len(old_block), len(new_block))):
        o = old_block[k] if k < len(old_block) else None
        w = new_block[k] if k < len(new_block) else None
        if o is not None and w is not None and _similar(o, w):
            left, right = _words(o, w, colors)
            rows.append(_Row("replace", i1 + k + 1, left, j1 + k + 1, right))
            continue
        if o is not None:
            rows.append(_Row("delete", i1 + k + 1, html.escape(o)))
        if w is not None:
            rows.append(_Row("insert", new_no=j1 + k + 1, new=html.escape(w)))
    return rows


def _cell(text: str, background: str | None, width: str = "") -> str:
    style = "white-space:pre-wrap;"
    if background:
        style += f"background-color:{background};"
    w = f' width="{width}"' if width else ""
    return f'<td{w} style="{style}">{text or "&nbsp;"}</td>'


def _gutter(number: int | None, colors: dict, background: str | None) -> str:
    style = f"color:{colors['gutter']};padding-left:6px;padding-right:6px;white-space:nowrap;"
    if background:
        style += f"background-color:{background};"
    return f'<td align="right" style="{style}">{number if number else ""}</td>'


def diff_html(
    old: str,
    new: str,
    *,
    side_by_side: bool = True,
    context: int | None = CONTEXT_LINES,
    dark: bool = False,
) -> str:
    """A diff of two values as an HTML table: side by side (old left, new
    right) or unified (removed lines then added ones, marked − and +)."""
    colors = DARK if dark else LIGHT
    if old == new:
        return "<p><i>No difference in the text.</i></p>"
    rows = diff_rows(old, new, context, colors)
    out = [
        '<table width="100%" cellspacing="0" cellpadding="2" '
        f'style="font-family:monospace;border-color:{colors["rule"]}">'
    ]
    for row in rows:
        out.append(_row_html(row, side_by_side, colors))
    out.append("</table>")
    return "".join(out)


def _row_html(row: _Row, side_by_side: bool, colors: dict) -> str:
    """The table row(s) for one diff row."""
    if row.kind == "fold":
        span = 4 if side_by_side else 3
        label = f"⋯ {row.folded} unchanged line{'s' if row.folded != 1 else ''}"
        return (
            f'<tr><td colspan="{span}" align="center" style="color:{colors["gutter"]};'
            f'background-color:{colors["fold"]}">{label}</td></tr>'
        )
    old_bg = colors["del_line"] if row.kind in ("delete", "replace") else None
    new_bg = colors["ins_line"] if row.kind in ("insert", "replace") else None
    if side_by_side:
        # an insert leaves the old side blank and a delete the new side
        return (
            f"<tr>{_gutter(row.old_no, colors, old_bg)}{_cell(row.old, old_bg, '50%')}"
            f"{_gutter(row.new_no, colors, new_bg)}{_cell(row.new, new_bg, '50%')}</tr>"
        )
    if row.kind == "equal":
        return (
            f"<tr>{_gutter(row.old_no, colors, None)}{_gutter(row.new_no, colors, None)}"
            f"{_cell('  ' + row.old, None, '100%')}</tr>"
        )
    out = []
    if row.kind in ("delete", "replace"):
        out.append(
            f"<tr>{_gutter(row.old_no, colors, old_bg)}{_gutter(None, colors, old_bg)}"
            f"{_cell('− ' + row.old, old_bg, '100%')}</tr>"
        )
    if row.kind in ("insert", "replace"):
        out.append(
            f"<tr>{_gutter(None, colors, new_bg)}{_gutter(row.new_no, colors, new_bg)}"
            f"{_cell('+ ' + row.new, new_bg, '100%')}</tr>"
        )
    return "".join(out)


def changes_html(
    changes: list[Change],
    *,
    side_by_side: bool = True,
    context: int | None = CONTEXT_LINES,
    dark: bool = False,
) -> str:
    """The diff for a selection of changes: one section per field, each the
    net change from before the earliest selected edit to after the latest."""
    if not changes:
        return "<p><i>Select a change to see what it did.</i></p>"
    parts = []
    for field, old, new, group in net_changes(changes):
        first, last = group[0], group[-1]
        if len(group) == 1:
            who = f"{html.escape(first.author)}, {html.escape(first.when_local)}"
        else:
            authors = sorted({c.author for c in group})
            who = (
                f"{len(group)} changes, {html.escape(first.when_local)} to "
                f"{html.escape(last.when_local)}, by {html.escape(', '.join(authors))}"
            )
        added, removed = line_counts(old, new)
        stats = f"+{added} −{removed}" if added or removed else ""
        parts.append(
            f"<h3>{html.escape(field_label(field))} "
            f"<small style='font-weight:normal'>{stats}</small></h3>"
            f"<p><small>{who}</small></p>"
            + diff_html(old, new, side_by_side=side_by_side, context=context, dark=dark)
        )
    return "<hr>".join(parts)
