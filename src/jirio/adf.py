"""Convert between Atlassian Document Format (ADF) and plain text.

Jira Cloud's v3 API returns and expects rich-text fields (description, text
custom fields) as ADF. CSV holds plain text, so CSV export flattens ADF and CSV
import wraps text back into ADF. JSON export/import passes ADF through
untouched, so formatting survives a JSON round trip but not a CSV one.
"""

from __future__ import annotations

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
    _walk(node, lines, [""])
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
    if kind in ("mention", "emoji"):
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


def _flush(lines: list[str], current: list[str]) -> None:
    if current[0].strip(" |"):
        lines.append(current[0].rstrip(" |"))
    current[0] = ""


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
