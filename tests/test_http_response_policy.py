"""The HTTP response policy checker rejects copied identity and size guards."""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_http_response_policy.py"
SPEC = importlib.util.spec_from_file_location("check_http_response_policy", SCRIPT)
assert SPEC is not None
assert SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

ROOT = Path(__file__).resolve().parents[1]


def test_repository_uses_the_shared_http_response_helper():
    """The current tree keeps identity and raw-body reads in the shared helper."""
    MODULE.check(ROOT)


def _write_tree(tmp_path, relative, source):
    """Write one scanned module beside an empty shared helper."""
    helper = tmp_path / "qdrant_memory" / "http_response.py"
    helper.parent.mkdir(parents=True)
    helper.write_text('"""Shared helper."""\n', encoding="utf-8")
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    (tmp_path / "scripts").mkdir(exist_ok=True)
    return tmp_path


@pytest.mark.parametrize(
    ("relative", "source", "needle"),
    [
        (
            "qdrant_memory/remote_client.py",
            "def _require_identity(response):\n"
            '    if response.headers.get("content-encoding", "identity") != "identity":\n'
            '        raise ValueError("encoded")\n',
            "Content-Encoding checks belong in qdrant_memory/http_response.py",
        ),
        (
            "qdrant_memory/qdrant_store.py",
            "def reject(response):\n"
            '    if response.headers.get("Content-Encoding", "identity") != "identity":\n'
            '        raise ValueError("encoded")\n',
            "use qdrant_memory.http_response",
        ),
        (
            "scripts/quality_openrouter_http.py",
            "from qdrant_memory import owner_llm\nLIMIT = owner_llm._MAX_OWNER_RESPONSE_BYTES\n",
            "_MAX_OWNER_RESPONSE_BYTES is private",
        ),
        (
            "qdrant_memory/shared_client.py",
            "def read(response):\n    return list(response.iter_raw())\n",
            r"iter_raw\(\) belongs in qdrant_memory/http_response.py",
        ),
    ],
)
def test_checker_rejects_copied_http_response_policy(tmp_path, relative, source, needle):
    """A reintroduced copy of the old per-call-site guard fails the check."""
    tree = _write_tree(tmp_path, relative, source)
    with pytest.raises(MODULE.Failure, match=needle):
        MODULE.check(tree)
