"""Contract and security tests for the cloud natural-conversation evaluation runner."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from ruamel.yaml import YAML

from scripts import run_natural_eval_cloud as runner

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "natural-eval-cloud.yml"
SHA_REF_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def _load_workflow() -> dict:
    return YAML(typ="base").load(WORKFLOW_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "model",
    [
        "google/gemma-4-26b-a4b-it:free",
        "google/gemma-4-31b-it:free",
        "liquid/lfm-2.5-2.6b:free",
    ],
)
def test_validate_free_chat_model_accepts_free_slugs(model: str) -> None:
    """Valid ':free' OpenRouter slugs pass validation unchanged."""
    assert runner.validate_free_chat_model(model) == model


@pytest.mark.parametrize(
    "model",
    [
        "",
        "openai/gpt-4o",
        "nvidia/nemotron-3.5-embed-1b",
        "google/gemma-4-26b-a4b-it:free;rm -rf /",
        "google/gemma 4:free",
        ":free",
    ],
)
def test_validate_free_chat_model_rejects_paid_or_unsafe_slugs(model: str) -> None:
    """Paid or malformed slugs must fail closed before calling OpenRouter."""
    with pytest.raises(ValueError, match=":free"):
        runner.validate_free_chat_model(model)


def test_collection_prefix_and_name_are_strictly_scoped() -> None:
    """Every Qdrant Cloud collection stays inside its run-scoped prefix."""
    prefix = "qm_nateval_12345_1_"
    assert runner.validate_collection_prefix(prefix) == prefix
    name = runner.build_collection_name(prefix, "F-current-turn-guarded", "NC095")
    assert name.startswith(prefix)
    assert re.fullmatch(r"qm_nateval_12345_1_[a-z0-9_]+", name) is not None
    with pytest.raises(ValueError, match="prefix"):
        runner.validate_collection_prefix("shared_prod_")


def test_arm_plugin_overrides_keep_defaults_off_for_c() -> None:
    """Arm C leaves optional flags absent while D and F enable them explicitly."""
    assert runner.build_arm_plugin_overrides("C", storage="embedded") == {}
    arm_d_local = runner.build_arm_plugin_overrides("D", storage="embedded")
    assert arm_d_local["search"]["current_turn"]["enabled"] is True
    assert arm_d_local["search"]["current_turn"]["timeout_seconds"] == pytest.approx(0.5)
    assert "extraction" not in arm_d_local
    arm_f_cloud = runner.build_arm_plugin_overrides("F", storage="cloud")
    assert arm_f_cloud["search"]["current_turn"]["timeout_seconds"] == pytest.approx(2.0)
    assert arm_f_cloud["extraction"]["admission"] == "guarded"
    with pytest.raises(ValueError, match="Unknown arm"):
        runner.build_arm_plugin_overrides("Z", storage="embedded")


def test_load_dataset_cases_covers_focused_and_openrouter_sets() -> None:
    """All configured focused and OpenRouter scenarios exist in the frozen dataset."""
    focused = runner.load_dataset_cases(runner.DATASET_DIR, runner.FOCUSED_CASES)
    assert len(focused) == len(runner.FOCUSED_CASES)
    assert [c["id"] for c in focused] == list(runner.FOCUSED_CASES)
    or_cases = runner.load_dataset_cases(runner.DATASET_DIR, runner.OPENROUTER_CASES)
    assert len(or_cases) == len(runner.OPENROUTER_CASES)
    with pytest.raises(ValueError, match="NC999"):
        runner.load_dataset_cases(runner.DATASET_DIR, ["NC999"])


def test_retry_delay_and_zero_cost_request_enforcement() -> None:
    """Backoff honors bounded Retry-After and OpenRouter payloads lock zero price."""
    assert runner.retry_delay_seconds({"Retry-After": "4"}, 0) == pytest.approx(4.0)
    assert runner.retry_delay_seconds({"Retry-After": "999"}, 1) == pytest.approx(2.0)
    assert runner.retry_delay_seconds({"Retry-After": "bad"}, 2) == pytest.approx(4.0)
    assert runner.retry_delay_seconds({}, 10, cap=15.0) == pytest.approx(15.0)

    payload = runner.enforce_openrouter_request_body(
        {"model": "paid/model", "models": ["fallback/model"], "messages": []},
        runner.DEFAULT_CHAT_MODEL,
    )
    assert payload["model"] == runner.DEFAULT_CHAT_MODEL
    assert "models" not in payload
    assert payload["provider"]["max_price"] == {"prompt": 0, "completion": 0}


def test_post_openrouter_chat_retries_429_and_parses_json(capsys) -> None:
    """Transient HTTP 429 retries once and succeeds without leaking headers."""
    calls = 0
    sleeps: list[float] = []

    class RetryStream(httpx.SyncByteStream):
        """Fail if the transient response body is consumed before backoff."""

        closed = False

        def __iter__(self):
            """Reject any attempt to consume the retry response."""
            raise AssertionError("unexpected retry body read")

        def close(self):
            """Record when the transport is released."""
            self.closed = True

    retry_stream = RetryStream()

    def backoff(delay):
        """Verify that the transport is already closed during backoff."""
        assert retry_stream.closed
        sleeps.append(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        """Return a transient error followed by a successful completion."""
        nonlocal calls
        calls += 1
        assert request.url.scheme == "https"
        assert request.url.host == "openrouter.ai"
        sent = json.loads(request.content.decode("utf-8"))
        assert sent["provider"]["max_price"] == {"prompt": 0, "completion": 0}
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, stream=retry_stream)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            json={
                "id": "ok",
                "usage": {"total_tokens": 19},
                "choices": [{"message": {"content": "hi"}}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        status, raw, ctype = runner.post_openrouter_chat(
            {"messages": [{"role": "user", "content": "ping"}]},
            chat_model=runner.DEFAULT_CHAT_MODEL,
            api_key="test-key-value",
            client=client,
            max_retries=2,
            sleep=backoff,
        )
    assert status == 200
    assert ctype == "application/json"
    assert json.loads(raw)["id"] == "ok"
    assert calls == 2
    assert sleeps == [1.0]
    trace = runner._timeout_progress(capsys.readouterr().err)
    assert [item.split()[-1] for item in trace.split(" | ")] == [
        "chat=1",
        "response=429",
        "backoff_ms=1000",
        "chat=2",
        "response=200",
        "tokens=19",
    ]


@pytest.mark.parametrize(
    ("encoding", "size", "error"),
    [("gzip", 1, "content encoding"), ("identity", 65537, "size limit")],
)
def test_openrouter_final_error_is_bounded(encoding, size, error):
    """Apply the response guard even after the last retry."""

    def handler(request):
        """Stream a terminal error outside the body policy."""
        return httpx.Response(
            429, headers={"Content-Encoding": encoding}, stream=httpx.ByteStream(b"x" * size)
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match=error):
            runner.post_openrouter_chat(
                {},
                chat_model=runner.DEFAULT_CHAT_MODEL,
                api_key="synthetic",
                client=client,
                max_retries=0,
            )


def test_openrouter_error_at_limit_is_preserved():
    """Forward an allowed terminal error unchanged."""
    body = b"x" * 65536

    def handler(request):
        """Stream an identity response exactly at the limit."""
        return httpx.Response(
            400, headers={"Content-Type": "text/plain"}, stream=httpx.ByteStream(body)
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert runner.post_openrouter_chat(
            {}, chat_model=runner.DEFAULT_CHAT_MODEL, api_key="synthetic", client=client
        ) == (400, body, "text/plain")


def test_post_openrouter_chat_requires_api_key() -> None:
    """Missing API key raises ValueError before opening any connection."""
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        runner.post_openrouter_chat(
            {"messages": []},
            chat_model=runner.DEFAULT_CHAT_MODEL,
            api_key="",
        )


def test_write_summary_with_digest_blocks_secrets(tmp_path: Path) -> None:
    """Summary digest matches written bytes and refuses to persist secret values."""
    path, digest = runner.write_summary_with_digest(
        tmp_path, {"ok": True, "mode": "openrouter"}, secret_values=["super-secret-token"]
    )
    assert path.exists()
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == expected
    assert (tmp_path / "summary.sha256").read_text(encoding="utf-8").strip() == expected
    with pytest.raises(RuntimeError, match="secret"):
        runner.write_summary_with_digest(
            tmp_path / "leak",
            {"note": "contains super-secret-token"},
            secret_values=["super-secret-token"],
        )


class _FakeQdrantClient:
    def __init__(self, names: list[str], fail_on: set[str] | None = None) -> None:
        self._names = set(names)
        self._fail_on = fail_on or set()

    def get_collections(self):
        return SimpleNamespace(collections=[SimpleNamespace(name=n) for n in sorted(self._names)])

    def delete_collection(self, name: str) -> None:
        if name in self._fail_on:
            raise RuntimeError("delete boom")
        self._names.discard(name)


def test_cleanup_prefixed_collections_handles_success_and_error() -> None:
    """Cleanup deletes only the run prefix and reports failures accurately."""
    prefix = "qm_nateval_99_1_"
    ok_client = _FakeQdrantClient([f"{prefix}a", f"{prefix}b", "other_collection"])
    report = runner.cleanup_prefixed_collections(ok_client, prefix)
    assert report["clean"] is True
    assert report["deleted"] == [f"{prefix}a", f"{prefix}b"]
    assert report["remaining"] == []
    assert ok_client.get_collections().collections[0].name == "other_collection"

    err_client = _FakeQdrantClient([f"{prefix}stuck"], fail_on={f"{prefix}stuck"})
    err_report = runner.cleanup_prefixed_collections(err_client, prefix)
    assert err_report["clean"] is False
    assert err_report["remaining"] == [f"{prefix}stuck"]
    assert len(err_report["errors"]) == 1


def test_nc108_stage_faults_and_dual_v1_v2_scoring() -> None:
    """NC108 checks isolate all 5 stages and scoring emits both v1 and v2 views."""
    nc108 = runner.run_nc108_stage_faults()
    assert nc108["passed"] is True
    assert nc108["startup_probe_stage"] == "startup_probe"
    assert len(nc108["stages_verified"]) == 5

    fake_case = {
        "id": "NC000",
        "facts": [
            {"id": "F1", "match": [["atlas"]], "save": True, "user": "alice", "profile": "main"}
        ],
        "steps": [{"op": "ask", "kind": "first", "text": "What project?", "expected": ["F1"]}],
    }
    fake_record = {
        "case": "NC000",
        "category": "demo",
        "split": "development",
        "status": "scored",
        "executed": True,
        "facts": fake_case["facts"],
        "expected_questions": [{"kind": "first", "answerable": True}],
        "trace": {
            "questions": [
                {
                    "step": 0,
                    "answer": "Atlas.",
                    "context": "Atlas.",
                    "cache": "Atlas.",
                    "ranking": [{"text": "Atlas."}],
                    "latency_ms": 10.0,
                }
            ]
        },
        "score": {
            "passed": True,
            "extraction": {"correct": 1, "total": 1, "found": 1, "expected": 1},
            "writes": {"irrelevant": 0, "total": 1},
            "questions": [
                {
                    "step": 0,
                    "kind": "first",
                    "answerable": True,
                    "multi_fact": False,
                    "expected": ["F1"],
                    "answer_correct": True,
                    "effective_recall": True,
                    "relevant_cache_hit": True,
                    "stale_injection": False,
                    "violations": {},
                    "retrieval": None,
                }
            ],
        },
    }
    scored = runner.score_lane_records([fake_record], {"NC000": fake_case})
    assert "v1" in scored
    assert "v2" in scored
    assert scored["v2"]["cases_scored"] == 1


def test_workflow_security_invariants() -> None:
    """Enforce workflow_dispatch-only triggers, SHA pins, gates, and safe env usage."""
    wf = _load_workflow()
    assert list(wf["on"].keys()) == ["workflow_dispatch"]
    inputs = wf["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs.keys()) == {"run_openrouter", "run_qdrant_cloud", "chat_model"}
    assert inputs["chat_model"]["default"] == runner.DEFAULT_CHAT_MODEL
    assert wf["permissions"] == {"contents": "read"}

    jobs = wf["jobs"]
    assert set(jobs.keys()) == {"openrouter-natural-eval", "qdrant-cloud-natural-eval"}
    for name, job in jobs.items():
        cond = job["if"]
        assert "github.event_name == 'workflow_dispatch'" in cond
        assert "github.ref == 'refs/heads/main'" in cond
        assert "github.repository == 'cnkang/hermes-plugin-qdrant-memory'" in cond
        for step in job["steps"]:
            if "uses" in step:
                assert SHA_REF_RE.fullmatch(step["uses"]) is not None, f"{name}: {step['uses']}"
            if "run" in step:
                assert "${{" not in step["run"], f"{name}: interpolation in run script"

    or_steps = jobs["openrouter-natural-eval"]["steps"]
    assert int(jobs["openrouter-natural-eval"]["timeout-minutes"]) == 45
    assert "NATEVAL_OPENROUTER_DEADLINE=" in or_steps[0]["run"]
    assert "+ 2400" in or_steps[0]["run"]
    assert jobs["openrouter-natural-eval"]["environment"] == "model-quality"
    assert any(
        s.get("name") == "Stop isolated Ollama server" and s.get("if") == "always()"
        for s in or_steps
    )

    qc_steps = jobs["qdrant-cloud-natural-eval"]["steps"]
    assert jobs["qdrant-cloud-natural-eval"]["environment"] == "qdrant-cloud"
    assert any(
        s.get("name") == "Build isolated dependencies through PM"
        and s.get("working-directory") == ".host"
        and "pm.build_env" in s.get("run", "")
        for s in or_steps
    )
    assert any(
        s.get("name") == "Build isolated dependencies through PM"
        and s.get("working-directory") == ".host"
        and "pm.build_env" in s.get("run", "")
        for s in qc_steps
    )
    assert any(
        '.test-env/bin/python" scripts/run_natural_eval_cloud.py openrouter' in s.get("run", "")
        for s in or_steps
    )
    assert any(
        '.test-env/bin/python" scripts/run_natural_eval_cloud.py qdrant-cloud' in s.get("run", "")
        for s in qc_steps
    )
    cleanup_steps = [
        s
        for s in qc_steps
        if s.get("name") == "Safety cleanup for prefixed Qdrant Cloud collections"
    ]
    assert len(cleanup_steps) == 1
    assert cleanup_steps[0]["if"] == "always()"
    assert (
        '.test-env/bin/python" scripts/run_natural_eval_cloud.py cleanup' in cleanup_steps[0]["run"]
    )
    assert (
        "qm_nateval_${{ github.run_id }}_${{ github.run_attempt }}_"
        in cleanup_steps[0]["env"]["EVAL_PREFIX"]
    )


def test_failure_summary_redacts_secrets_and_flags_failed_arms() -> None:
    """Failed records emit redacted error diagnostics and cause non-zero exit detection."""
    secret_url = "https://example-cluster.cloud.qdrant.io:6333"
    secret_key = "qdrant-super-secret-key"
    records = [
        {
            "case": "NC031",
            "arm": "C",
            "status": "failed",
            "trace": {
                "error": {
                    "type": "ModuleNotFoundError",
                    "message": f"failed connecting to {secret_url}\nwith key {secret_key}",
                }
            },
        }
    ]
    failures = runner._summarize_failures(records, [secret_url, secret_key])
    assert len(failures) == 1
    assert failures[0]["case"] == "NC031"
    assert failures[0]["error_type"] == "ModuleNotFoundError"
    assert secret_url not in failures[0]["message"]
    assert secret_key not in failures[0]["message"]
    assert "[REDACTED]" in failures[0]["message"]

    assert runner._arms_have_failures({}) is True
    assert runner._arms_have_failures({"C": {"v1": {"counts": {"validly_scored": 0, "failed": 0}}}})
    assert runner._arms_have_failures({"C": {"v1": {"counts": {"validly_scored": 1, "failed": 1}}}})
    assert not runner._arms_have_failures(
        {"C": {"v1": {"counts": {"validly_scored": 1, "failed": 0}}}}
    )


def test_arm_driver_applies_prefixed_collection_name_matching_cleanup(tmp_path: Path) -> None:
    """Remote collections use the run-scoped prefix so cleanup deletes every created one."""
    prefix = "qm_nateval_77_2_"
    cname = runner.build_collection_name(prefix, "C-default", "NC031")
    home = tmp_path / "profiles" / "main"
    home.mkdir(parents=True)
    job = {
        "run_id": "77_2",
        "lane": {"id": "C-default", "arm": "C", "source": str(ROOT)},
        "case": {"id": "NC031", "steps": []},
        "config": {
            "storage": "cloud",
            "qdrant_url": "https://example.invalid:6333",
            "chat_model": "fixture-chat-v1",
            "extraction": "hermes",
            "embedding": "fixture",
            "embedding_model": "fixture-lexical-v1",
            "embedding_dimensions": 128,
            "collection_name": cname,
            "plugin_overrides": {},
        },
        "work": str(tmp_path),
        "profile": "main",
        "trace": runner.initial_trace(),
    }
    fake_service = SimpleNamespace(url="http://127.0.0.1:1")
    driver = runner._ArmDriver(job, fake_service)
    driver.configure()
    plugin_cfg = json.loads((home / "qdrant-memory.json").read_text(encoding="utf-8"))
    created_name = plugin_cfg["qdrant"]["collection"]
    assert created_name.startswith(prefix)

    client = _FakeQdrantClient([created_name, "unrelated_collection"])
    report = runner.cleanup_prefixed_collections(client, prefix)
    assert report["clean"] is True
    assert report["deleted"] == [created_name]
    assert len(report["deleted"]) == 1


def test_validate_free_chat_model_imports_without_httpx() -> None:
    """Pre-install slug validation runs with stdlib only (no top-level httpx import)."""
    import subprocess
    import sys

    code = (
        "import sys; sys.path.insert(0, '.'); sys.modules['httpx'] = None; "
        "from scripts.run_natural_eval_cloud import validate_free_chat_model; "
        "print(validate_free_chat_model('google/gemma-4-31b-it:free'))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        check=True,
        capture_output=True,
        text=True,
    )
    assert proc.stdout.strip() == "google/gemma-4-31b-it:free"


def test_case_timeout_reports_only_bounded_progress(monkeypatch, capsys, tmp_path):
    """Preserve the timeout while excluding untrusted stderr and partial lines."""

    def timeout(cmd, **kwargs):
        """Simulate a timeout with mixed untrusted and diagnostic lines."""
        assert kwargs["timeout"] == 300
        raise runner.subprocess.TimeoutExpired(
            cmd,
            300,
            stderr=(
                b"eval_ms=10 capture=0\n" * 30
                + b"Authorization: Bearer synthetic-secret\n"
                + b"eval_ms=32 response=429 synthetic-secret\n"
                + b"eval_ms=33 tokens=synthetic-secret\n"
                + b"eval_ms=34 response=429\n"
                + b"eval_ms=35 backoff_ms=1"
            ),
        )

    monkeypatch.setattr(runner.subprocess, "run", timeout)
    with pytest.raises(runner.subprocess.TimeoutExpired):
        runner._run_case_subprocess(
            tmp_path / "input", tmp_path / "out", secret_values=["synthetic-secret"]
        )
    log = capsys.readouterr().err
    assert "synthetic-secret" not in log
    assert log.count("eval_ms=") == 24
    assert log.endswith("eval_ms=34 response=429\n")
    assert runner._timeout_progress(None) == "no request progress"


@pytest.mark.parametrize("phase", ["capture", "recall", "diagnostic", "unknown"])
def test_embedding_progress_preserves_known_service_phases(phase, monkeypatch, capsys):
    """A diagnostic or unknown phase must never be reported as capture."""

    def forward(self, url, body, key_env):
        """Return a synthetic embedding response without opening a connection."""
        return 200, b"{}", "application/json"

    monkeypatch.setattr(runner.ModelService, "forward", forward)
    service = object.__new__(runner.OpenRouterModelService)
    service.phase = phase
    service.forward("http://localhost/embeddings", {}, None)
    trace = runner._timeout_progress(capsys.readouterr().err)
    expected = [] if phase == "unknown" else [f"{phase}=0"]
    assert [item.split()[-1] for item in trace.split(" | ")] == [
        *expected,
        "embedding=0",
        "response=200",
    ]


def test_free_chat_budget_is_uniform_and_bounded(monkeypatch, tmp_path):
    """Give every real-model arm the same wall clock without extending request limits."""
    observed = []
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-test-only")
    monkeypatch.setattr(runner, "_preflight_ollama", lambda *args: None)

    def record_case(payload, out, *, timeout, secret_values):
        """Inspect the exact worker inputs without making a network call."""
        data = runner.read_json(payload)
        assert data["config"]["request_timeout"] == 90
        assert data["config"]["drain_timeout"] == 60
        observed.append((data["arm"]["id"], data["case"]["id"], timeout))
        return {}

    monkeypatch.setattr(runner, "_run_case_subprocess", record_case)
    monkeypatch.setattr(runner, "_score_arm_with_failures", lambda *_: {})
    args = SimpleNamespace(
        chat_model=runner.DEFAULT_CHAT_MODEL,
        ollama_url="http://localhost",
        host=tmp_path,
        output=tmp_path,
        run_id="budget",
    )
    assert runner._cmd_openrouter(args) == 1  # Missing scores still fail.
    assert observed == [
        (arm["id"], case_id, 450) for arm in runner.ARMS for case_id in runner.OPENROUTER_CASES
    ]
    assert runner.read_json(tmp_path / "summary.json")["case_timeout_seconds"] == 450


@pytest.mark.parametrize("expired", [True, False])
def test_incomplete_openrouter_run_preserves_failure_checkpoint(monkeypatch, tmp_path, expired):
    """An exhausted job or a hung worker must never look like a scored run."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-test-only")
    monkeypatch.setenv(
        "NATEVAL_OPENROUTER_DEADLINE", str(int(runner.time.time()) + (100 if expired else 900))
    )
    monkeypatch.setattr(runner, "_preflight_ollama", lambda *_: None)

    def timeout(*args, **kwargs):
        """An exhausted job cannot start a worker."""
        assert not expired
        raise runner.subprocess.TimeoutExpired("case", 450)

    monkeypatch.setattr(runner, "_run_case_subprocess", timeout)
    args = SimpleNamespace(
        chat_model=runner.DEFAULT_CHAT_MODEL,
        ollama_url="http://localhost",
        host=tmp_path,
        output=tmp_path,
        run_id="deadline",
    )
    if expired:
        assert runner._cmd_openrouter(args) == 1
    else:
        with pytest.raises(runner.subprocess.TimeoutExpired):
            runner._cmd_openrouter(args)
    path = tmp_path / "summary.json"
    data = runner.read_json(path)
    assert data["status"] == "incomplete" and "arms" not in data
    assert data["reason"] == ("insufficient_job_budget" if expired else "worker_pending")
    assert data["case"] == runner.OPENROUTER_CASES[0]
    assert (
        hashlib.sha256(path.read_bytes()).hexdigest() in (tmp_path / "summary.sha256").read_text()
    )
