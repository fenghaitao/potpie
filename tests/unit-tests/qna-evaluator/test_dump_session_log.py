"""
Unit tests for dump_session_log.py — jsonl_to_session_log() and _resolve_jsonl().

No network access, no potpie app imports.  All tests use tmp_path fixtures.

Copyright 2025 Intel Corporation
Licensed under the Apache License, Version 2.0
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Ensure dump_session_log is importable (it lives in the scripts/ directory)
# ---------------------------------------------------------------------------
_SCRIPTS_DIR = (
    Path(__file__).parents[3].resolve()
    / ".kiro/skills/potpie-evaluator/scripts"
)
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import dump_session_log as _mod


# ---------------------------------------------------------------------------
# Helpers to build synthetic JSONL spans
# ---------------------------------------------------------------------------

def _span(
    name: str,
    start_time: int = 1000,
    status: str = "OK",
    system_instructions=None,
    tool_definitions=None,
    input_messages=None,
    output_messages=None,
) -> dict:
    """Build a minimal span dict as ConversationFileExporter would produce."""
    attrs: dict = {}
    if system_instructions is not None:
        attrs["gen_ai.system_instructions"] = json.dumps(system_instructions)
    if tool_definitions is not None:
        attrs["gen_ai.tool.definitions"] = json.dumps(tool_definitions)
    if input_messages is not None:
        attrs["gen_ai.input.messages"] = json.dumps(input_messages)
    if output_messages is not None:
        attrs["gen_ai.output.messages"] = json.dumps(output_messages)
    return {
        "span_id": "abc",
        "name": name,
        "start_time": start_time,
        "status": status,
        "attributes": attrs,
    }


def _write_jsonl(path: Path, spans: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(s) for s in spans), encoding="utf-8")


# ---------------------------------------------------------------------------
# jsonl_to_session_log — file existence
# ---------------------------------------------------------------------------

class TestJsonlToSessionLogFileHandling:

    def test_missing_file_returns_empty_string(self, tmp_path):
        result = _mod.jsonl_to_session_log(tmp_path / "does_not_exist.jsonl")
        assert result == ""

    def test_empty_file_returns_empty_string(self, tmp_path):
        p = tmp_path / "empty.jsonl"
        p.write_text("", encoding="utf-8")
        assert _mod.jsonl_to_session_log(p) == ""

    def test_only_blank_lines_returns_empty_string(self, tmp_path):
        p = tmp_path / "blanks.jsonl"
        p.write_text("\n\n\n", encoding="utf-8")
        assert _mod.jsonl_to_session_log(p) == ""

    def test_malformed_json_lines_are_skipped(self, tmp_path):
        p = tmp_path / "bad.jsonl"
        # mix of bad JSON and a non-chat span → no output
        p.write_text('not json\n{"name": "running tool", "start_time": 1}\n', encoding="utf-8")
        assert _mod.jsonl_to_session_log(p) == ""

    def test_non_chat_spans_are_skipped(self, tmp_path):
        p = tmp_path / "tool_only.jsonl"
        _write_jsonl(p, [_span("running tool"), _span("agent run")])
        assert _mod.jsonl_to_session_log(p) == ""


# ---------------------------------------------------------------------------
# jsonl_to_session_log — turn structure
# ---------------------------------------------------------------------------

class TestJsonlToSessionLogTurnStructure:

    def _simple_chat_span(self, start_time=1000) -> dict:
        return _span(
            "chat gpt-4o",
            start_time=start_time,
            output_messages=[{
                "finish_reason": "stop",
                "parts": [{"type": "text", "content": "Hello"}],
            }],
        )

    def test_single_chat_span_produces_one_turn_header(self, tmp_path):
        p = tmp_path / "single.jsonl"
        _write_jsonl(p, [self._simple_chat_span()])
        result = _mod.jsonl_to_session_log(p)
        assert "[LLM TURN 1]" in result
        assert "[LLM TURN 2]" not in result

    def test_two_chat_spans_produce_two_turn_headers(self, tmp_path):
        p = tmp_path / "two.jsonl"
        _write_jsonl(p, [
            self._simple_chat_span(start_time=1000),
            self._simple_chat_span(start_time=2000),
        ])
        result = _mod.jsonl_to_session_log(p)
        assert "[LLM TURN 1]" in result
        assert "[LLM TURN 2]" in result

    def test_spans_sorted_by_start_time(self, tmp_path):
        """Spans written out of order must be sorted so turn numbering is correct."""
        p = tmp_path / "unsorted.jsonl"
        early = _span("chat gpt-4o", start_time=500, output_messages=[{
            "finish_reason": "stop",
            "parts": [{"type": "text", "content": "first"}],
        }])
        late = _span("chat gpt-4o", start_time=9000, output_messages=[{
            "finish_reason": "stop",
            "parts": [{"type": "text", "content": "second"}],
        }])
        # Write late span before early span in the file
        _write_jsonl(p, [late, early])
        result = _mod.jsonl_to_session_log(p)
        # "first" (early) must appear before "second" (late)
        assert result.index("first") < result.index("second")

    def test_turn_separator_uses_equals_signs(self, tmp_path):
        p = tmp_path / "sep.jsonl"
        _write_jsonl(p, [self._simple_chat_span()])
        result = _mod.jsonl_to_session_log(p)
        assert "=" * 60 in result

    def test_span_name_and_status_in_turn_header(self, tmp_path):
        p = tmp_path / "hdr.jsonl"
        _write_jsonl(p, [_span("chat claude-3", status="ERROR")])
        result = _mod.jsonl_to_session_log(p)
        assert "chat claude-3" in result
        assert "ERROR" in result


# ---------------------------------------------------------------------------
# jsonl_to_session_log — block content extraction
# ---------------------------------------------------------------------------

class TestJsonlToSessionLogBlocks:

    def test_system_instructions_extracted(self, tmp_path):
        p = tmp_path / "sys.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", system_instructions=[
            {"type": "text", "content": "You are a QnA specialist."},
        ])])
        result = _mod.jsonl_to_session_log(p)
        assert "[SYSTEM INSTRUCTIONS]" in result
        assert "You are a QnA specialist." in result

    def test_non_text_system_instructions_skipped(self, tmp_path):
        p = tmp_path / "sys_ntext.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", system_instructions=[
            {"type": "image_url", "url": "http://example.com/img.png"},
        ])])
        result = _mod.jsonl_to_session_log(p)
        # [SYSTEM INSTRUCTIONS] block should not appear (no text parts)
        assert "[SYSTEM INSTRUCTIONS]" not in result

    def test_available_tools_extracted(self, tmp_path):
        p = tmp_path / "tools.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", tool_definitions=[
            {"name": "fetch_file"}, {"name": "get_code_file_structure"},
        ])])
        result = _mod.jsonl_to_session_log(p)
        assert "[AVAILABLE TOOLS]" in result
        assert "fetch_file" in result
        assert "get_code_file_structure" in result

    def test_user_message_extracted(self, tmp_path):
        p = tmp_path / "user.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", input_messages=[
            {"role": "user", "parts": [{"type": "text", "content": "What is the entry point?"}]},
        ])])
        result = _mod.jsonl_to_session_log(p)
        assert "[USER]" in result
        assert "What is the entry point?" in result

    def test_tool_call_response_in_input_extracted(self, tmp_path):
        p = tmp_path / "tcr.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", input_messages=[
            {"role": "tool", "parts": [{
                "type": "tool_call_response",
                "name": "fetch_file",
                "result": "def main(): pass",
            }]},
        ])])
        result = _mod.jsonl_to_session_log(p)
        assert "[TOOL RESULT]  name=fetch_file" in result
        assert "def main(): pass" in result

    def test_tool_call_response_dict_result_serialised(self, tmp_path):
        """Non-string tool result must be JSON-serialised, not crash."""
        p = tmp_path / "tcr_dict.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", input_messages=[
            {"role": "tool", "parts": [{
                "type": "tool_call_response",
                "name": "some_tool",
                "result": {"key": "value"},
            }]},
        ])])
        result = _mod.jsonl_to_session_log(p)
        assert "[TOOL RESULT]  name=some_tool" in result
        assert '"key"' in result

    def test_assistant_text_extracted(self, tmp_path):
        p = tmp_path / "asst.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", output_messages=[{
            "finish_reason": "stop",
            "parts": [{"type": "text", "content": "The entry point is main.py."}],
        }])])
        result = _mod.jsonl_to_session_log(p)
        assert "[ASSISTANT]  finish_reason=stop" in result
        assert "The entry point is main.py." in result

    def test_tool_call_in_output_extracted(self, tmp_path):
        p = tmp_path / "tc.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", output_messages=[{
            "finish_reason": "tool_calls",
            "parts": [{"type": "tool_call", "name": "fetch_file", "arguments": {"path": "main.py"}}],
        }])])
        result = _mod.jsonl_to_session_log(p)
        assert "[TOOL CALL]  name=fetch_file" in result
        assert "main.py" in result

    def test_tool_call_dict_arguments_serialised(self, tmp_path):
        """Dict arguments must be JSON-serialised rather than raising TypeError."""
        p = tmp_path / "tc_dict.jsonl"
        _write_jsonl(p, [_span("chat gpt-4o", output_messages=[{
            "finish_reason": "tool_calls",
            "parts": [{"type": "tool_call", "name": "search", "arguments": {"query": "foo bar"}}],
        }])])
        result = _mod.jsonl_to_session_log(p)
        assert "[TOOL CALL]  name=search" in result
        assert "foo bar" in result

    def test_malformed_system_instructions_json_falls_back_to_raw(self, tmp_path):
        """If gen_ai.system_instructions is not valid JSON, the raw string is used."""
        p = tmp_path / "bad_sys.jsonl"
        span = _span("chat gpt-4o")
        span["attributes"]["gen_ai.system_instructions"] = "not valid json {"
        _write_jsonl(p, [span])
        result = _mod.jsonl_to_session_log(p)
        assert "[SYSTEM INSTRUCTIONS]" in result
        assert "not valid json {" in result

    def test_malformed_input_messages_falls_back_to_raw(self, tmp_path):
        p = tmp_path / "bad_input.jsonl"
        span = _span("chat gpt-4o")
        span["attributes"]["gen_ai.input.messages"] = "bad json"
        _write_jsonl(p, [span])
        result = _mod.jsonl_to_session_log(p)
        assert "[INPUT]" in result


# ---------------------------------------------------------------------------
# _resolve_jsonl
# ---------------------------------------------------------------------------

class TestResolveJsonl:

    def test_exact_match(self, tmp_path):
        f = tmp_path / "abc123.jsonl"
        f.write_text("{}", encoding="utf-8")
        result = _mod._resolve_jsonl("abc123", tmp_path)
        assert result == f

    def test_prefix_match_unique(self, tmp_path):
        f = tmp_path / "abc123-full.jsonl"
        f.write_text("{}", encoding="utf-8")
        result = _mod._resolve_jsonl("abc123", tmp_path)
        assert result == f

    def test_no_match_returns_none(self, tmp_path):
        result = _mod._resolve_jsonl("nonexistent", tmp_path)
        assert result is None

    def test_ambiguous_prefix_returns_none(self, tmp_path, capsys):
        (tmp_path / "abc-1.jsonl").write_text("{}", encoding="utf-8")
        (tmp_path / "abc-2.jsonl").write_text("{}", encoding="utf-8")
        result = _mod._resolve_jsonl("abc", tmp_path)
        assert result is None
        # Warning should be printed to stderr
        captured = capsys.readouterr()
        assert "Ambiguous" in captured.err

    def test_exact_takes_precedence_over_prefix(self, tmp_path):
        exact = tmp_path / "abc.jsonl"
        prefix = tmp_path / "abcdef.jsonl"
        exact.write_text("{}", encoding="utf-8")
        prefix.write_text("{}", encoding="utf-8")
        result = _mod._resolve_jsonl("abc", tmp_path)
        assert result == exact
