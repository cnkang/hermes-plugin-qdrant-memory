"""Exercise the Hermes hook protocol with fictional credentials."""

import json
import subprocess
import sys
from io import StringIO

import pytest

from qdrant_memory.hermes_credential_guard import BLOCK_MESSAGE, main


@pytest.mark.parametrize(
    ("kind", "fields", "blocked"),
    [
        ("pre_llm_call", {"extra": {"user_message": "API key is 'Fixture-Only-7351'."}}, True),
        (
            "pre_llm_call",
            {
                "extra": {
                    "user_message": [{"type": "text", "text": "API key is 'Fixture-Only-7351'."}]
                }
            },
            True,
        ),
        (
            "pre_tool_call",
            {
                "tool_input": {
                    "calls": [{"arguments": {"query": "API key is 'Fixture-Only-7351'."}}]
                }
            },
            True,
        ),
        ("pre_tool_call", {"tool_input": {"password": "Fixture-Only-7351"}}, True),
        ("pre_llm_call", {"extra": {"user_message": "Get the Cedar deployment notes."}}, False),
        ("post_llm_call", {"extra": {"user_message": "API key is 'Fixture-Only-7351'."}}, False),
    ],
)
def test_hook_blocks_recognized_credentials_without_echo(
    kind, fields, blocked, monkeypatch, capsys
):
    """Pass only a constant refusal on stdout and keep ordinary requests eligible."""
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"hook_event_name": kind, **fields})))
    assert main() == 0
    result = capsys.readouterr()
    expected = {"action": "block", "message": BLOCK_MESSAGE} if blocked else {}
    if blocked and kind == "pre_llm_call":
        expected["retain_prompt"] = False
    assert json.loads(result.out) == expected
    assert not result.err


@pytest.mark.parametrize("payload", ["{", "[]", '{"hook_event_name": "pre_llm_call", "extra": []}'])
def test_hook_rejects_malformed_event_without_echo(payload, monkeypatch, capsys):
    """Report bad JSON and invalid event shapes without exposing the payload."""
    monkeypatch.setattr(sys, "stdin", StringIO(payload))
    assert main() == 1
    result = capsys.readouterr()
    assert not result.out
    assert result.err == "Invalid credential hook input.\n"


def test_hook_module_entrypoint_on_stdin():
    """Keep a subprocess check for the module entrypoint used by Hermes."""
    result = subprocess.run(
        [sys.executable, "-m", "qdrant_memory.hermes_credential_guard"],
        input='{"hook_event_name": "pre_llm_call"}',
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(result.stdout) == {}
    assert not result.stderr
