"""Exercise the Hermes hook protocol with fictional credentials."""

import json
import subprocess
import sys

import pytest

from qdrant_memory.hermes_credential_guard import BLOCK_MESSAGE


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
    ],
)
def test_hook_blocks_recognized_credentials_without_echo(kind, fields, blocked):
    """Pass only a constant refusal on stdout and keep ordinary requests eligible."""
    result = subprocess.run(
        [sys.executable, "-m", "qdrant_memory.hermes_credential_guard"],
        input=json.dumps({"hook_event_name": kind, **fields}),
        text=True,
        capture_output=True,
        check=True,
    )
    expected = {"action": "block", "message": BLOCK_MESSAGE} if blocked else {}
    if blocked and kind == "pre_llm_call":
        expected["retain_prompt"] = False
    assert json.loads(result.stdout) == expected
    assert not result.stderr
