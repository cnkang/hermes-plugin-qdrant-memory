"""Opt-in Hermes shell hook for recognized credentials in inbound text or tool arguments."""

import json
import sys

from .credential_detector import contains_credential

BLOCK_MESSAGE = "Credential content was blocked. Use a secret manager and share only a reference."


def verdict(event):
    """Check the active turn or tool input without inspecting unrelated history."""
    kind = event.get("hook_event_name")
    if kind == "pre_llm_call":
        value = event.get("extra", {}).get("user_message")
        if isinstance(value, list):
            value = "\n".join(
                block["text"]
                for block in value
                if isinstance(block, dict) and isinstance(block.get("text"), str)
            )
    elif kind == "pre_tool_call":
        value = event.get("tool_input")
    else:
        return {}
    # A tool may pass the label and value as separate JSON fields.
    structured = kind == "pre_tool_call" and isinstance(value, dict)
    if contains_credential(value) or (
        structured and contains_credential(json.dumps(value, ensure_ascii=False))
    ):
        result = {"action": "block", "message": BLOCK_MESSAGE}
        if kind == "pre_llm_call":
            result["retain_prompt"] = False
        return result
    return {}


def main():
    """Implement the Hermes shell-hook JSON protocol without echoing rejected input."""
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict):
            raise ValueError
        result = verdict(event)
    except (ValueError, AttributeError):
        print("Invalid credential hook input.", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
