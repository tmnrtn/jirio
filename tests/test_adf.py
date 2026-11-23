from jirio.adf import adf_to_text, text_to_adf

DOC = {
    "type": "doc",
    "version": 1,
    "content": [
        {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Steps"}]},
        {
            "type": "bulletList",
            "content": [
                {
                    "type": "listItem",
                    "content": [
                        {"type": "paragraph", "content": [{"type": "text", "text": "one"}]}
                    ],
                },
                {
                    "type": "listItem",
                    "content": [
                        {"type": "paragraph", "content": [{"type": "text", "text": "two"}]}
                    ],
                },
            ],
        },
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "ask "},
                {"type": "mention", "attrs": {"id": "x", "text": "@Sam"}},
                {"type": "hardBreak"},
                {"type": "text", "text": "thanks", "marks": [{"type": "strong"}]},
            ],
        },
    ],
}


def test_adf_to_text():
    assert adf_to_text(DOC) == "Steps\n- one\n- two\nask @Sam\nthanks"


def test_adf_to_text_handles_empty():
    assert adf_to_text(None) == ""
    assert adf_to_text("plain") == "plain"


def test_text_to_adf_round_trips():
    assert adf_to_text(text_to_adf("line 1\nline 2")) == "line 1\nline 2"


def test_text_to_adf_blank_is_none():
    assert text_to_adf("  ") is None
