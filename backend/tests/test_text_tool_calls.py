from app.agents.text_tool_calls import extract_text_tool_calls
from app.llm.base import ToolCall

NAMES = {"search", "read_file"}


def test_plain_json_call() -> None:
    text = '{"name": "search", "arguments": {"query": "convert|rate", "regex": true}}'
    assert extract_text_tool_calls(text, NAMES) == [
        ToolCall("text_call_0", "search", {"query": "convert|rate", "regex": True})
    ]


def test_fenced_tagged_and_openai_formats() -> None:
    fenced = '```json\n{"name": "read_file", "arguments": {"path": "a.ts"}}\n```'
    tagged = (
        '<tool_call>\n{"name": "read_file", "arguments": "{\\"path\\": \\"a.ts\\"}"}\n</tool_call>'
    )
    openai = '{"function": {"name": "read_file", "arguments": {"path": "a.ts"}}}'
    for text in (fenced, tagged, openai):
        assert [c.arguments for c in extract_text_tool_calls(text, NAMES)] == [{"path": "a.ts"}]


def test_multiple_calls_one_per_line() -> None:
    text = (
        '{"name": "search", "arguments": {"query": "a"}}\n'
        '{"name": "search", "arguments": {"query": "b"}}'
    )
    assert [c.arguments["query"] for c in extract_text_tool_calls(text, NAMES)] == ["a", "b"]


def test_normal_text_and_unknown_tools_are_ignored() -> None:
    assert extract_text_tool_calls("La funzione è in src/a.ts", NAMES) == []
    assert extract_text_tool_calls('Ecco: {"name": "search", "arguments": {}}', NAMES) == []
    assert extract_text_tool_calls('{"name": "rm_rf", "arguments": {}}', NAMES) == []
    assert extract_text_tool_calls('{"esempio": 1}', NAMES) == []


def test_a_call_followed_by_the_handoff_is_still_a_call() -> None:
    """Visto nel benchmark: qwen2.5-coder scrive la chiamata e subito dopo la consegna."""
    text = (
        '```json\n{"name": "propose_edit", "arguments": {"path": "action.php", '
        '"old_text": "$a - $b", "new_text": "$a + $b"}}\n```\n\n## Consegna\n- Fatto: somma'
    )
    [call] = extract_text_tool_calls(text, {"propose_edit", "read_file"})
    assert call.name == "propose_edit" and call.arguments["new_text"] == "$a + $b"
    # Un esempio di codice qualsiasi o uno strumento non offerto non diventano chiamate.
    assert extract_text_tool_calls('Ecco:\n```json\n{"a": 1}\n```', {"propose_edit"}) == []
    assert (
        extract_text_tool_calls(
            'Vedi:\n```json\n{"name": "rm_rf", "arguments": {}}\n```', {"propose_edit"}
        )
        == []
    )


def test_a_bare_json_call_followed_by_text_is_a_call() -> None:
    text = '{"name": "read_file", "arguments": {"path": "action.php"}}\n\nLeggo il file.'
    [call] = extract_text_tool_calls(text, {"read_file"})
    assert call.arguments == {"path": "action.php"}
