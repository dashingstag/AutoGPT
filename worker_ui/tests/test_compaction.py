"""Transcript compaction — harness must manage message size so Ollama never
front-prunes the user turn (upstream ollama#17778/#18107: qwen3.5 templates
reject histories with no plain user message, 'no user query found')."""

from worker_ui.worker import compact_transcript, estimate_tokens


def make_messages(tool_sizes=(8000, 8000, 8000, 8000)):
    msgs = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "Begin the task now: write the arc"},
    ]
    for i, size in enumerate(tool_sizes):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file", "arguments": "{}"}}]})
        msgs.append({"role": "tool", "name": "read_file", "content": "x" * size})
    return msgs


def test_small_transcript_untouched():
    msgs = make_messages((100, 100))
    out = compact_transcript(msgs, budget=10000)
    assert out[-1]["content"] == "x" * 100


def test_large_tool_results_compacted_and_user_preserved():
    msgs = make_messages()
    est = estimate_tokens(msgs)
    budget = est // 2
    out = compact_transcript(msgs, budget=budget)
    assert estimate_tokens(out) <= budget
    # system and initial user message always survive intact
    assert out[0]["role"] == "system" and out[0]["content"] == "system prompt"
    assert out[1]["role"] == "user" and "Begin the task now" in out[1]["content"]
    # oldest tool output replaced with placeholder
    assert "compacted" in out[3]["content"]


def test_recent_messages_stay_intact():
    msgs = make_messages()
    out = compact_transcript(msgs, budget=estimate_tokens(msgs) // 2, keep_recent=4)
    # the last tool result is within the keep-recent window — never compacted
    assert out[-1]["content"] == "x" * 8000


def test_text_mode_tool_results_also_compacted():
    msgs = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "Begin the task now"},
        {"role": "user", "content": "[tool result: read_file]\n" + "y" * 8000},
        {"role": "user", "content": "[tool result: read_file]\n" + "z" * 8000},
        {"role": "assistant", "content": "recent"},
    ]
    out = compact_transcript(msgs, budget=2000)
    assert estimate_tokens(out) <= 2000
    assert out[1]["content"] == "Begin the task now"


def test_estimate_tokens_scales_with_content():
    small = estimate_tokens([{"role": "user", "content": "abcd"}])
    large = estimate_tokens([{"role": "user", "content": "abcd" * 100}])
    assert large > small
