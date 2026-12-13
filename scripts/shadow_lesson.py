"""Operator-only dry run for one claim and a separately supplied host evidence bundle."""

import argparse
import json
import sys

from qdrant_memory.credential_detector import contains_credential


def read_object(stream):
    """Read one bounded JSON object while rejecting duplicate fields."""

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate field")
        return result

    raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Oversized input")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("Expected an object")
    return value


def text_field(value):
    """Reject invisible-only fields, NULs and unpaired JSON surrogate escapes."""
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return any(char.isprintable() and not char.isspace() for char in value)


def evaluate_candidate(context, supplied, refs, candidate):
    """Compare one proposed lesson with trusted host classifications for the same claim."""
    if not isinstance(context, dict) or not all(
        text_field(context.get(k)) for k in ("project", "revision")
    ):
        return "invalid_input"
    if not isinstance(supplied, dict) or not isinstance(refs, list) or not text_field(candidate):
        return "invalid_input"
    if not all(text_field(ref) for ref in refs) or len(set(refs)) != len(refs):
        return "invalid_input"
    for ref, item in supplied.items():
        if (
            not text_field(ref)
            or not isinstance(item, dict)
            or not all(text_field(item.get(k)) for k in ("project", "revision", "kind", "verdict"))
        ):
            return "invalid_input"
    if contains_credential((context, supplied, refs, candidate)):
        return "sensitive_input"
    scoped = {
        ref: item
        for ref, item in supplied.items()
        if (item["project"], item["revision"]) == (context["project"], context["revision"])
    }
    if any(
        item["kind"] == "user_confirmation"
        and item["verdict"] == "supports"
        and not text_field(item.get("text"))
        for item in scoped.values()
    ):
        return "invalid_input"
    if any(
        item["kind"] in {"ci_result", "user_confirmation"} and item["verdict"] == "contradicts"
        for item in scoped.values()
    ):
        return "review_conflict"
    if not refs:
        return "unverified"
    if any(ref not in supplied for ref in refs):
        return "unknown_reference"
    if any(ref not in scoped for ref in refs):
        return "wrong_context"
    if any(
        (scoped[ref]["kind"], scoped[ref]["verdict"])
        not in {("user_confirmation", "supports"), ("ci_result", "passed")}
        for ref in refs
    ):
        return "unverified"
    if any(
        scoped[ref]["kind"] == "user_confirmation"
        and scoped[ref]["verdict"] == "supports"
        and scoped[ref].get("text") == candidate
        for ref in refs
    ):
        return "match"
    return "unverified"


def main():
    """Load host evidence separately from the untrusted candidate on stdin."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-bundle", required=True, help="Operator-provided synthetic evidence")
    args = parser.parse_args()
    try:
        with open(args.host_bundle, "rb") as stream:
            host = read_object(stream)
        proposal = read_object(sys.stdin.buffer)
        if set(proposal) != {"lesson", "refs"} or set(host) != {"context", "artifacts"}:
            raise ValueError("Unexpected fields")
        decision = evaluate_candidate(
            host["context"], host["artifacts"], proposal["refs"], proposal["lesson"]
        )
    except (OSError, ValueError, RecursionError):
        decision = "invalid_input"
    print(json.dumps({"purpose": "qdrant-memory.lesson", "shadow_decision": decision}))
    return int(decision == "invalid_input")


if __name__ == "__main__":
    sys.exit(main())
