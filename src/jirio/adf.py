"""Convert between Atlassian Document Format (ADF) and plain text.

Jira Cloud's v3 API returns and expects rich-text fields (description, text
custom fields) as ADF. CSV holds plain text, so CSV export flattens ADF and CSV
import wraps text back into ADF. JSON export/import passes ADF through
untouched, so formatting survives a JSON round trip but not a CSV one.
"""

from __future__ import annotations

import json
import re
from typing import Any

_BLOCK_NODES = {
    "paragraph",
    "heading",
    "blockquote",
    "codeBlock",
    "listItem",
    "rule",
    "panel",
    "tableRow",
    "mediaGroup",
    "mediaSingle",
}


def is_adf(value: Any) -> bool:
    return isinstance(value, dict) and value.get("type") == "doc"


def adf_to_text(node: Any) -> str:
    """Flatten an ADF document to plain text, one line per block."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    lines: list[str] = []
    current = [""]
    _walk(node, lines, current)
    _flush(lines, current)  # an inline node on its own, such as a status
    text = "\n".join(lines)
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def _walk(node: dict, lines: list[str], current: list[str]) -> None:
    kind = node.get("type")
    if kind == "text":
        current[0] += node.get("text", "")
        return
    if kind == "hardBreak":
        _flush(lines, current)
        return
    if kind == "tableRow":
        _flush(lines, current)
        cells = [_cell_text(c) for c in node.get("content") or [] if isinstance(c, dict)]
        lines.append(" | ".join(cells))
        return
    if kind in ("mention", "emoji", "status"):
        current[0] += node.get("attrs", {}).get("text", "")
        return
    if kind == "inlineCard":
        current[0] += node.get("attrs", {}).get("url", "")
        return
    if kind == "rule":
        _flush(lines, current)
        lines.append("----")
        return

    if kind == "listItem":
        current[0] += "- "
    for child in node.get("content", []) or []:
        if isinstance(child, dict):
            _walk(child, lines, current)
        if kind == "tableRow":
            current[0] += " | "
    if kind in _BLOCK_NODES:
        _flush(lines, current)


def _cell_text(cell: dict) -> str:
    """A table cell on one line: its paragraphs and line breaks joined with
    commas (or a space after a colon or other punctuation)."""
    lines: list[str] = []
    current = [""]
    for child in cell.get("content") or []:
        if isinstance(child, dict):
            _walk(child, lines, current)
    _flush(lines, current)
    text = ""
    for line in (line.strip() for line in lines):
        if not line:
            continue
        if text:
            text += " " if text[-1] in ":;,.!?" else ", "
        text += line
    return text


def _flush(lines: list[str], current: list[str]) -> None:
    if current[0].strip(" |"):
        lines.append(current[0].rstrip(" |"))
    current[0] = ""


# Jira's changelog holds rich text as wiki markup. What wiki markup can't say
# (tables with cell ids, panels, layouts...) it embeds as ADF JSON in a macro:
# {adf:display=block}{"type":"table",...}{adf}
_ADF_MACRO = re.compile(r"\{adf(?::([^}]*))?\}\s*")
_ADF_END = re.compile(r"\s*\{adf\}")


def expand_adf_macros(text: str) -> str:
    """Replace each {adf}...{adf} macro in wiki markup with its readable text.
    Macros that don't parse are left as they are."""
    if "{adf" not in text:
        return text
    out, pos = [], 0
    decoder = json.JSONDecoder()
    for start in _ADF_MACRO.finditer(text):
        if start.start() < pos:
            continue  # inside a macro already replaced
        try:
            node, json_end = decoder.raw_decode(text, start.end())
        except ValueError:
            continue
        end = _ADF_END.match(text, json_end)
        if not end:
            continue
        nodes = node if isinstance(node, list) else [node]
        readable = "\n".join(adf_to_text(n) for n in nodes if isinstance(n, dict))
        if "display=inline" in (start.group(1) or ""):
            readable = " ".join(readable.split("\n"))
        out += [text[pos : start.start()], readable]
        pos = end.end()
    out.append(text[pos:])
    return "".join(out)


def text_to_adf(text: str | None) -> dict | None:
    """Wrap plain text in a minimal ADF document: one paragraph per line."""
    if text is None or not text.strip():
        return None
    content = []
    for line in text.replace("\r\n", "\n").split("\n"):
        paragraph: dict[str, Any] = {"type": "paragraph"}
        if line:
            paragraph["content"] = [{"type": "text", "text": line}]
        content.append(paragraph)
    return {"type": "doc", "version": 1, "content": content}


# What each container may hold, for the checks below (a subset of the ADF schema:
# the rules a hand-edited or generated document most often breaks).
_CHILDREN = {
    "bulletList": {"listItem"},
    "orderedList": {"listItem"},
    "table": {"tableRow"},
    "tableRow": {"tableHeader", "tableCell"},
    "tableCell": {"paragraph", "bulletList", "orderedList", "codeBlock", "heading", "panel"},
    "tableHeader": {"paragraph", "bulletList", "orderedList", "codeBlock", "heading", "panel"},
}


def repair_adf(node: Any) -> Any:
    """Fix the one unambiguous mistake: a single node where ADF wants a list
    ("content": {...} rather than "content": [{...}]). Returns a copy."""
    if isinstance(node, list):
        return [repair_adf(n) for n in node]
    if not isinstance(node, dict):
        return node
    out = {k: repair_adf(v) for k, v in node.items()}
    if isinstance(out.get("content"), dict):
        out["content"] = [out["content"]]
    if isinstance(out.get("marks"), dict):
        out["marks"] = [out["marks"]]
    return out


def adf_problems(doc: Any) -> list[str]:
    """Structural errors Jira would reject the whole edit for. Empty if fine."""
    problems: list[str] = []
    if not is_adf(doc):
        return ["not a rich-text document (type 'doc')"]
    _check(doc, "doc", problems)
    return problems


def _check(node: Any, path: str, problems: list[str]) -> None:
    if not isinstance(node, dict) or not isinstance(node.get("type"), str):
        problems.append(f"{path}: expected a node, found {type(node).__name__}")
        return
    kind = node["type"]
    if kind == "text" and (not isinstance(node.get("text"), str) or not node["text"]):
        problems.append(f"{path}: text node without text")
    marks = node.get("marks", [])
    if not isinstance(marks, list) or not all(isinstance(m, dict) and "type" in m for m in marks):
        problems.append(f"{path}: marks must be a list of marks")
    if "content" not in node:
        return
    content = node["content"]
    if not isinstance(content, list):
        problems.append(f"{path}: {kind} content must be a list")
        return
    _check_children(content, kind, path, problems)


def _check_children(content: list, kind: str, path: str, problems: list[str]) -> None:
    allowed = _CHILDREN.get(kind)
    for child in content:
        where = f"{path} > {child.get('type') if isinstance(child, dict) else '?'}"
        if allowed and isinstance(child, dict) and child.get("type") not in allowed:
            problems.append(f"{where}: {child.get('type')} can't go in {kind}")
        _check(child, where, problems)
