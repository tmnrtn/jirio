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


def _table(cell_content):
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [{"type": "tableCell", "attrs": {}, "content": cell_content}],
                    }
                ],
            }
        ],
    }


PARA = {"type": "paragraph", "content": [{"type": "text", "text": "cell"}]}


def test_adf_problems_finds_what_jira_rejects():
    from jirio.adf import adf_problems

    assert adf_problems(_table([PARA])) == []
    assert adf_problems(_table(PARA)) == [
        "doc > table > tableRow > tableCell: tableCell content must be a list"
    ]
    assert adf_problems(_table([{"type": "text", "text": "x"}])) == [
        "doc > table > tableRow > tableCell > text: text can't go in tableCell"
    ]
    assert adf_problems(_table(["x"])) == [
        "doc > table > tableRow > tableCell > ?: expected a node, found str"
    ]
    empty = {
        "type": "doc",
        "version": 1,
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": ""}]}],
    }
    assert adf_problems(empty) == ["doc > paragraph > text: text node without text"]
    assert adf_problems({"type": "paragraph"}) == ["not a rich-text document (type 'doc')"]
    assert adf_problems(text_to_adf("a\n\nb")) == []


def test_repair_adf_wraps_single_nodes_only():
    from jirio.adf import adf_problems, repair_adf

    broken = _table(PARA)
    fixed = repair_adf(broken)
    assert fixed == _table([PARA])
    assert broken == _table(PARA)  # a copy: the input is untouched
    assert adf_problems(repair_adf(_table([{"type": "text", "text": "x"}])))  # not guessed at
