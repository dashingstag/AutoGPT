"""Text-mode tool call extraction tests."""

from worker_ui.worker import extract_text_tool_call


def test_plain_json():
    out = extract_text_tool_call(
        '{"tool_call": {"name": "write_file", "arguments": {"path": "a.txt", "content": "hi"}}}'
    )
    assert out is not None
    assert out["name"] == "write_file"
    assert out["arguments"]["path"] == "a.txt"


def test_fenced_json():
    out = extract_text_tool_call(
        '```json\n{"tool_call": {"name": "finish", "arguments": {"summary": "done"}}}\n```'
    )
    assert out is not None
    assert out["name"] == "finish"


def test_embedded_in_prose():
    out = extract_text_tool_call(
        'I will now write the file. {"tool_call": {"name": "write_file", "arguments": {"path": "x", "content": "y"}}}'
    )
    assert out is not None
    assert out["name"] == "write_file"


def test_nested_braces_in_strings():
    out = extract_text_tool_call(
        '{"tool_call": {"name": "write_file", "arguments": {"content": "use {curly} braces"}}}'
    )
    assert out is not None
    assert out["arguments"]["content"] == "use {curly} braces"


def test_no_tool_call_returns_none():
    assert extract_text_tool_call("Just some ordinary text response.") is None
    assert extract_text_tool_call('{"not_a_tool": true}') is None
    assert extract_text_tool_call("") is None


def test_escaped_quotes_in_strings():
    out = extract_text_tool_call(
        '{"tool_call": {"name": "write_file", "arguments": {"content": "she said \\"hi\\""}}}'
    )
    assert out is not None
    assert out["arguments"]["content"] == 'she said "hi"'


def test_raw_newlines_inside_markdown_string_are_tolerated():
    payload = (
        '{"tool_call": {"name": "write_file", "arguments": '
        '{"path": "story.md", "content": "# Title\n\nfirst paragraph"}}}'
    )
    out = extract_text_tool_call(payload)
    assert out is not None
    assert out["name"] == "write_file"
    assert out["arguments"]["content"] == "# Title\n\nfirst paragraph"
