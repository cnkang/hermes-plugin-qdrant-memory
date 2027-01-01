#!/usr/bin/env python3
"""Run locked cloud natural-conversation evaluations (OpenRouter free + Qdrant Cloud).

Keeps frozen v1/v2 scoring modules and historical datasets untouched while:
- Enforcing ``:free`` OpenRouter chat models with ``max_price: 0`` paired with
  local Ollama ``qwen3-embedding:0.6b`` (1024d) for zero paid API cost.
- Using unique ``qm_nateval_<run_id>_<run_attempt>_`` collections on Qdrant Cloud
  with ``try/finally`` cleanup and independent verification reporting.
- Scoring every arm (C default, D current_turn, F current_turn + guarded) with
  both frozen v1 and proposed v2 scorers side by side.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qdrant_memory import http_response  # noqa: E402
from scripts.natural_eval.models import ModelService  # noqa: E402
from scripts.natural_eval.scoring import aggregate as aggregate_v1  # noqa: E402
from scripts.natural_eval.scoring import score_case  # noqa: E402
from scripts.natural_eval.scoring_v2 import aggregate_v2  # noqa: E402
from scripts.natural_eval.worker import (  # noqa: E402
    Driver,
    atomic_json,
    ephemeral_owner_token,
    initial_trace,
    install_network_guard,
    next_profile,
    prepare_profiles,
    read_json,
)
from scripts.natural_eval_stage_faults import (  # noqa: E402
    VALID_STAGES,
    FaultSpec,
    StageFaultController,
    classify_embed_stage,
)

DATASET_DIR = ROOT / "tests" / "quality" / "natural-conversation-v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OLLAMA_EMBED_MODEL = "qwen3-embedding:0.6b"
OLLAMA_EMBED_DIMENSIONS = 1024
OLLAMA_EMBED_DIGEST = "ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d"

DEFAULT_CHAT_MODEL = "google/gemma-4-31b-it:free"
FREE_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}:free$")
COLLECTION_PREFIX_RE = re.compile(r"^qm_nateval_[0-9]+_[0-9]+_$")
SAFE_SEGMENT_RE = re.compile(r"[^a-z0-9_]+")

FOCUSED_CASES: tuple[str, ...] = (
    "NC031",
    "NC035",
    "NC036",
    "NC037",
    "NC038",
    "NC040",
    "NC042",
    "NC044",
    "NC071",
    "NC072",
    "NC073",
    "NC074",
    "NC075",
    "NC089",
    "NC091",
    "NC092",
    "NC093",
    "NC094",
    "NC095",
)

# Paid calls remain disabled. Allow for several sequential completions per case.
OPENROUTER_CASE_TIMEOUT_SECONDS = 450
OPENROUTER_CASES: tuple[str, ...] = (
    "NC035",
    "NC036",
    "NC037",
    "NC038",
    "NC040",
    "NC042",
    "NC044",
    "NC071",
    "NC072",
    "NC073",
    "NC074",
    "NC075",
    "NC089",
    "NC091",
    "NC095",
)

ARMS: tuple[dict[str, str], ...] = (
    {"id": "C-default", "arm": "C"},
    {"id": "D-current-turn", "arm": "D"},
    {"id": "F-current-turn-guarded", "arm": "F"},
)

CURRENT_TURN_MIN_SCORE = 0.35


def validate_free_chat_model(model: str) -> str:
    """Reject empty, malformed, or non-free OpenRouter model slugs."""
    if not isinstance(model, str) or not FREE_MODEL_RE.fullmatch(model):
        raise ValueError(f"OpenRouter chat model must match ':free' policy: {model!r}")
    return model


def validate_collection_prefix(prefix: str) -> str:
    """Require an exact run-scoped disposable collection prefix."""
    if not isinstance(prefix, str) or not COLLECTION_PREFIX_RE.fullmatch(prefix):
        raise ValueError(f"Invalid disposable collection prefix: {prefix!r}")
    return prefix


def build_collection_name(prefix: str, lane_id: str, case_id: str) -> str:
    """Build a deterministic Qdrant Cloud collection name under ``prefix``."""
    safe_prefix = validate_collection_prefix(prefix)
    lane_part = SAFE_SEGMENT_RE.sub("_", lane_id.casefold()).strip("_")[:18]
    case_part = SAFE_SEGMENT_RE.sub("_", case_id.casefold()).strip("_")[:12]
    digest = hashlib.sha256(f"{safe_prefix}{lane_id}:{case_id}".encode()).hexdigest()[:8]
    return f"{safe_prefix}{lane_part}_{case_part}_{digest}"


def build_arm_plugin_overrides(arm: str, *, storage: str) -> dict[str, Any]:
    """Return optional plugin config overrides for arms C, D, and F."""
    if arm == "C":
        return {}
    timeout = 2.0 if storage == "cloud" else 0.5
    current_turn = {
        "search": {
            "current_turn": {
                "enabled": True,
                "timeout_seconds": timeout,
                "min_score": CURRENT_TURN_MIN_SCORE,
            }
        }
    }
    if arm == "D":
        return current_turn
    if arm == "F":
        return {**current_turn, "extraction": {"admission": "guarded"}}
    raise ValueError(f"Unknown arm: {arm!r}")


def load_dataset_cases(
    dataset_dir: Path, case_ids: tuple[str, ...] | list[str]
) -> list[dict[str, Any]]:
    """Load frozen cases matching ``case_ids`` in order, failing if any is missing."""
    by_id: dict[str, dict[str, Any]] = {}
    for split in ("development.json", "holdout.json"):
        data = json.loads((dataset_dir / split).read_text(encoding="utf-8"))
        for case in data.get("cases", []):
            by_id[case["id"]] = case
    missing = [cid for cid in case_ids if cid not in by_id]
    if missing:
        raise ValueError(f"Missing frozen scenario(s): {', '.join(missing)}")
    return [by_id[cid] for cid in case_ids]


def retry_delay_seconds(headers: dict[str, str], attempt: int, *, cap: float = 30.0) -> float:
    """Compute a bounded backoff delay honoring numeric ``Retry-After``."""
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw:
        try:
            delay = float(raw)
            if 0 <= delay <= cap:
                return delay
        except ValueError:
            pass
    return min(float(2**attempt), cap)


def enforce_openrouter_request_body(body: dict[str, Any], chat_model: str) -> dict[str, Any]:
    """Pin the selected free model and enforce zero-cost routing."""
    model = validate_free_chat_model(chat_model)
    payload = {k: v for k, v in body.items() if k != "models"}
    payload["model"] = model
    provider = dict(payload.get("provider") or {})
    provider["max_price"] = {"prompt": 0, "completion": 0}
    payload["provider"] = provider
    return payload


def _read_error_status_and_headers(response: httpx.Response) -> tuple[int, dict[str, str]]:
    return response.status_code, dict(response.headers)


_CASE_START = time.monotonic()
_PROGRESS_LINE = re.compile(
    r"eval_ms=[0-9]{1,9} (?:chat|embedding|response|backoff_ms|tokens|capture|recall|diagnostic)=-?[0-9]{1,9}"
)


def _progress(event: str, count: int = 0) -> None:
    """Emit only fixed labels and counts inside the isolated worker."""
    if type(count) is int and -1 <= count <= 999_999_999:
        elapsed = int((time.monotonic() - _CASE_START) * 1000)
        print(f"eval_ms={elapsed} {event}={count}", file=sys.stderr, flush=True)


def _timeout_progress(stderr: bytes | str | None) -> str:
    """Never forward arbitrary child logs, URLs, headers, bodies or errors."""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    complete = (stderr or "").rpartition("\n")[0]
    lines = [line for line in complete.splitlines() if _PROGRESS_LINE.fullmatch(line)]
    return " | ".join(lines[-24:]) or "no request progress"


def post_openrouter_chat(
    body: dict[str, Any],
    *,
    chat_model: str,
    api_key: str,
    client: httpx.Client | None = None,
    max_retries: int = 3,
    sleep=time.sleep,
    timeout: float = 60.0,
) -> tuple[int, bytes, str]:
    """Send one bounded zero-cost chat request to OpenRouter with 429/5xx retries."""
    if not api_key:
        raise ValueError("OPENROUTER_API_KEY is required")
    payload = enforce_openrouter_request_body(body, chat_model)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
    }
    url = f"{OPENROUTER_BASE_URL}/chat/completions"
    own_client = client is None
    if own_client:
        import httpx

        active = httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout)
    else:
        active = client
    try:
        for attempt in range(max_retries + 1):
            _progress("chat", attempt + 1)
            with active.stream("POST", url, json=payload, headers=headers) as response:
                status, resp_headers = _read_error_status_and_headers(response)
                _progress("response", status)
                if status in (429, 502, 503, 504) and attempt < max_retries:
                    # Drop the error stream before backoff without running a decoder.
                    response.close()
                    delay = retry_delay_seconds(resp_headers, attempt)
                    _progress("backoff_ms", int(delay * 1000))
                    sleep(delay)
                    continue
                if status == 200:
                    data = http_response.read_identity_json(
                        response,
                        max_bytes=http_response.MAX_OWNER_RESPONSE_BYTES,
                    )
                    usage = data.get("usage") if isinstance(data, dict) else None
                    if isinstance(usage, dict):
                        _progress("tokens", usage.get("total_tokens", -1))
                    return 200, json.dumps(data).encode("utf-8"), "application/json"
                raw = http_response.read_identity_bytes(response, max_bytes=65536)
                return status, raw, resp_headers.get("content-type", "application/json")
    finally:
        if own_client:
            active.close()
    raise RuntimeError("OpenRouter retry loop exited unexpectedly")


class OpenRouterModelService(ModelService):
    """Loopback proxy forwarding chat/extraction to free OpenRouter and embeds to Ollama."""

    def __init__(self, config: dict[str, Any], *, api_key: str) -> None:
        """Bind the validated free chat model and in-memory OpenRouter credential."""
        super().__init__(config)
        self._api_key = api_key
        self._chat_model = validate_free_chat_model(config["chat_model"])

    def forward(self, url: str, body: dict[str, Any], key_env: str | None):
        """Route chat completions to bounded zero-cost OpenRouter and embeddings locally."""
        phase = self.phase
        if phase in ("capture", "recall", "diagnostic"):
            _progress(phase)
        if url.endswith("/chat/completions"):
            upstream = dict(body)
            upstream["stream"] = False
            return post_openrouter_chat(
                upstream,
                chat_model=self._chat_model,
                api_key=self._api_key,
                timeout=float(self.config.get("request_timeout", 90)),
            )
        _progress("embedding")
        result = super().forward(url, body, key_env)
        _progress("response", result[0])
        return result


def assert_no_secrets(text: str, secret_values: list[str]) -> None:
    """Fail loudly if any secret string or URL leaked into serialized output."""
    for secret in secret_values:
        if secret and len(secret) >= 6 and secret in text:
            raise RuntimeError("Refusing to write artifact containing a secret value")


def _redact_text(text: str, secret_values: list[str], *, limit: int = 240) -> str:
    """Replace secret values, collapse whitespace, and bound diagnostic length."""
    cleaned = " ".join(str(text).split())
    for secret in secret_values:
        if secret and len(secret) >= 6 and secret in cleaned:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned[:limit]


def _summarize_failures(
    records: list[dict[str, Any]], secret_values: list[str]
) -> list[dict[str, str]]:
    """Collect concise redacted error diagnostics for any non-scored case records."""
    failures: list[dict[str, str]] = []
    for record in records:
        if record.get("status") == "scored":
            continue
        err = (record.get("trace") or {}).get("error") or {}
        failures.append(
            {
                "case": str(record.get("case", "")),
                "arm": str(record.get("arm", "")),
                "error_type": str(err.get("type", "Unknown")),
                "message": _redact_text(err.get("message", ""), secret_values),
            }
        )
    return failures


def _arms_have_failures(arms_report: dict[str, Any]) -> bool:
    """Return True if any arm scored zero valid cases or recorded any failure."""
    if not arms_report:
        return True
    for arm_data in arms_report.values():
        counts = (arm_data.get("v1") or {}).get("counts") or {}
        if counts.get("validly_scored", 0) == 0 or counts.get("failed", 0) > 0:
            return True
    return False


def write_summary_with_digest(
    output_dir: Path, summary: dict[str, Any], *, secret_values: list[str] | None = None
) -> tuple[Path, str]:
    """Write ``summary.json`` and ``summary.sha256`` after verifying no secret leakage."""
    serialized = json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    assert_no_secrets(serialized, secret_values or [])
    raw = serialized.encode("utf-8")
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / "summary.json"
    summary_path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    (output_dir / "summary.sha256").write_bytes((digest + "\n").encode("utf-8"))
    return summary_path, digest


def cleanup_prefixed_collections(client: Any, prefix: str) -> dict[str, Any]:
    """Delete every Qdrant collection under ``prefix`` and verify none remain."""
    safe_prefix = validate_collection_prefix(prefix)
    names = sorted(c.name for c in client.get_collections().collections)
    targets = [name for name in names if name.startswith(safe_prefix)]
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    for name in targets:
        try:
            client.delete_collection(name)
            deleted.append(name)
        except Exception as exc:
            errors.append({"collection": name, "error": type(exc).__name__})
    remaining = sorted(
        c.name for c in client.get_collections().collections if c.name.startswith(safe_prefix)
    )
    return {
        "prefix": safe_prefix,
        "deleted": deleted,
        "remaining": remaining,
        "errors": errors,
        "clean": not remaining and not errors,
    }


def _make_qdrant_client(url: str, api_key: str):
    from qdrant_client import QdrantClient

    from qdrant_memory.config import validate_url

    validate_url(url, cloud=True, api_key=api_key)
    return QdrantClient(url=url, api_key=api_key, trust_env=False, timeout=30)


def run_nc108_stage_faults() -> dict[str, Any]:
    """Verify all five fault stages remain isolated and startup probe cannot consume capture."""
    probe_stage = classify_embed_stage(
        [("qdrant_memory.qdrant_store", "initialize")],
        texts=["embedding dimension probe"],
    )
    if probe_stage != "startup_probe":
        raise RuntimeError(f"Expected startup_probe classification, got {probe_stage}")

    stage_results: dict[str, dict[str, Any]] = {}
    for stage in sorted(VALID_STAGES):
        controller = StageFaultController([FaultSpec(stage=stage, mode="once")])
        for other in sorted(VALID_STAGES):
            if other == stage:
                continue
            if controller.check(other, turn=0) is not None:
                raise RuntimeError(f"Stage {other} unexpectedly consumed fault for {stage}")
        hit = controller.check(stage, turn=0)
        if hit is None or hit.stage != stage:
            raise RuntimeError(f"Target fault stage {stage} was not triggered")
        controller.assert_target_stages_exercised()
        stage_results[stage] = controller.summary()
    return {
        "case": "NC108",
        "startup_probe_stage": probe_stage,
        "stages_verified": sorted(stage_results),
        "details": stage_results,
        "passed": True,
    }


def score_lane_records(
    records: list[dict[str, Any]], cases_by_id: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Score one arm's records with both frozen v1 and proposed v2 scorers."""
    v1_summary = aggregate_v1(records, len(records))
    v2_summary = aggregate_v2(records, cases_by_id)
    return {"v1": v1_summary, "v2": v2_summary}


def _apply_plugin_overrides(home: Path, overrides: dict[str, Any], collection: str | None) -> None:
    path = home / "qdrant-memory.json"
    plugin = read_json(path)
    if collection:
        plugin["qdrant"]["collection"] = collection
    for key, value in overrides.items():
        plugin[key] = value
    path.write_text(json.dumps(plugin), encoding="utf-8")
    path.chmod(0o600)


class _ArmDriver(Driver):
    """Thin Driver wrapper applying arm config overrides and explicit collection names."""

    def configure(self):
        super().configure()
        overrides = self.config.get("plugin_overrides") or {}
        collection = self.config.get("collection_name")
        if overrides or collection:
            _apply_plugin_overrides(self.home, overrides, collection)


def _run_single_case(
    *,
    host: Path,
    case: dict[str, Any],
    arm: dict[str, str],
    config: dict[str, Any],
    run_id: str,
    api_key: str | None,
    collection_name: str | None,
) -> dict[str, Any]:
    """Execute one case inside a disposable subprocess-isolated work directory."""
    work = Path(tempfile.mkdtemp(prefix=f"nateval-{arm['arm']}-{case['id']}-"))
    lane = {"id": arm["id"], "arm": arm["arm"], "source": str(ROOT)}
    case_cfg = dict(config)
    case_cfg["plugin_overrides"] = build_arm_plugin_overrides(arm["arm"], storage=config["storage"])
    if collection_name:
        case_cfg["collection_name"] = collection_name

    trace = initial_trace()
    prepare_profiles(work, case, lane, case_cfg)
    index = 0
    profile = "main"
    ok = False
    try:
        while index < len(case["steps"]):
            job = {
                "run_id": run_id,
                "lane": lane,
                "case": case,
                "config": case_cfg,
                "work": str(work),
                "profile": profile,
                "start": index,
                "trace": trace,
                "output": str(work / "phase.json"),
            }
            result = _execute_arm_phase(host=host, job=job, api_key=api_key)
            trace = result["trace"]
            if not result["ok"]:
                ok = False
                break
            index = result["next"]
            profile = next_profile(case, index, profile)
            ok = True
    finally:
        shutil.rmtree(work, ignore_errors=True)

    record: dict[str, Any] = {
        "lane": lane["id"],
        "arm": lane["arm"],
        "case": case["id"],
        "category": case["category"],
        "split": case["split"],
        "facts": case["facts"],
        "executed": True,
        "status": "scored" if ok else "failed",
        "trace": trace,
        "expected_questions": [
            {"kind": s["kind"], "answerable": bool(s["expected"])}
            for s in case["steps"]
            if s["op"] == "ask"
        ],
    }
    if ok:
        record["score"] = score_case(case, trace)
    return record


def _execute_arm_phase(*, host: Path, job: dict[str, Any], api_key: str | None) -> dict[str, Any]:
    """Run one phase in a clean worker call with optional OpenRouter proxy."""
    if str(host) not in sys.path:
        sys.path.insert(0, str(host))
    work = Path(job["work"])
    trace = job["trace"]
    config = job["config"]
    home = work / "profiles" / job["profile"]
    os.environ.update(
        {
            "HOME": str(work / "home"),
            "HERMES_HOME": str(home),
            "HERMES_RUNTIME_DIR": str(work / "runtime"),
            "TMPDIR": str(work / "tmp"),
            "QM_NATURAL_EVAL_TOKEN": ephemeral_owner_token(work),
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
    )
    if config["storage"] == "cloud":
        key_env = config.get("qdrant_key_env", "QDRANT_API_KEY")
        if os.environ.get(key_env):
            os.environ["QDRANT_API_KEY"] = os.environ[key_env]
    port_file = work / "model-port.json"
    if port_file.exists():
        config = {**config, "_port": read_json(port_file)["port"]}
    service = (
        OpenRouterModelService(config, api_key=api_key or "")
        if config["model_mode"] == "real"
        else ModelService(config)
    )
    service.start()
    if not port_file.exists():
        atomic_json(port_file, {"port": service.server.server_port})
    service.phase = "recall" if trace.get("boundary_seen") else "capture"
    driver = _ArmDriver(job, service)
    result: dict[str, Any] = {"ok": False, "next": job["start"]}
    try:
        driver.configure()
        result["next"] = driver.run()
        result["ok"] = True
    except BaseException as exc:
        trace["error"] = {"type": type(exc).__name__, "message": str(exc)[:300]}
        if driver.agent is not None:
            try:
                driver.close()
            except BaseException:
                pass
    finally:
        service.close()
        trace["calls"].extend(service.calls)
        trace["final_records"] = driver.all_records()
        result["trace"] = trace
        atomic_json(job["output"], result)
    return result


def _last_nonempty_line(text: str) -> str:
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _run_case_subprocess(
    payload_path: Path,
    out_path: Path,
    timeout: int = 300,
    *,
    secret_values: list[str] | None = None,
) -> dict[str, Any]:
    """Invoke a single case in an isolated Python process so state never leaks."""
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "_case",
        "--input",
        str(payload_path),
        "--output",
        str(out_path),
    ]
    try:
        proc = subprocess.run(cmd, check=False, timeout=timeout, capture_output=True, text=True)
    except subprocess.TimeoutExpired as exc:
        progress = _timeout_progress(exc.stderr)
        assert_no_secrets(progress, secret_values or [])
        print(f"Isolated case timed out after {timeout}s: {progress}", file=sys.stderr)
        raise
    if proc.returncode != 0 or not out_path.exists():
        tail = _last_nonempty_line(proc.stderr or proc.stdout or "")
        detail = _redact_text(tail, secret_values or []) if tail else "no output"
        raise RuntimeError(f"Isolated case worker failed (exit={proc.returncode}): {detail}")
    return read_json(out_path)


def _preflight_ollama(url: str, model: str) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url.rstrip("/") + "/api/tags", timeout=10) as response:
        tags = json.loads(response.read(1024 * 1024))
    names = {m.get("name") for m in tags.get("models", [])}
    if model not in names:
        raise RuntimeError(f"Ollama embedding model not installed: {model}")


def _score_arm_with_failures(
    records: list[dict[str, Any]],
    cases_by_id: dict[str, dict[str, Any]],
    secret_values: list[str],
) -> dict[str, Any]:
    report = score_lane_records(records, cases_by_id)
    failures = _summarize_failures(records, secret_values)
    if failures:
        report["failures"] = failures
    return report


def _cmd_openrouter(args: argparse.Namespace) -> int:
    chat_model = validate_free_chat_model(args.chat_model)
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        raise SystemExit("OPENROUTER_API_KEY is required")
    deadline = os.environ.get("NATEVAL_OPENROUTER_DEADLINE")
    remaining = min(2400, int(deadline) - time.time()) if deadline else 2400
    stop_at = time.monotonic() + remaining
    _preflight_ollama(args.ollama_url, OLLAMA_EMBED_MODEL)
    cases = load_dataset_cases(DATASET_DIR, OPENROUTER_CASES)
    cases_by_id = {c["id"]: c for c in cases}
    config = {
        "model_mode": "real",
        "chat_model": chat_model,
        "chat_url": OPENROUTER_BASE_URL,
        "chat_key_env": "OPENROUTER_API_KEY",
        "extraction": "hermes",
        "extraction_url": OPENROUTER_BASE_URL,
        "extraction_model": chat_model,
        "embedding": "ollama",
        "embedding_url": args.ollama_url,
        "embedding_model": OLLAMA_EMBED_MODEL,
        "embedding_dimensions": OLLAMA_EMBED_DIMENSIONS,
        "storage": "embedded",
        "qdrant_url": None,
        "context_length": 128000,
        "drain_timeout": 60,
        "request_timeout": 90,
    }
    secrets_list = [api_key]
    arms_report: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="nateval-or-") as tmp:
        for arm in ARMS:
            records = []
            for case in cases:
                payload = Path(tmp) / f"{arm['id']}-{case['id']}.in.json"
                out = Path(tmp) / f"{arm['id']}-{case['id']}.out.json"
                atomic_json(
                    payload,
                    {
                        "host": str(Path(args.host).resolve()),
                        "case": case,
                        "arm": arm,
                        "config": config,
                        "run_id": args.run_id,
                        "collection_name": None,
                    },
                )
                # Keep a score-free checkpoint even if the isolated worker times out.
                exhausted = stop_at - time.monotonic() < OPENROUTER_CASE_TIMEOUT_SECONDS
                checkpoint = {
                    "format": "natural-eval-openrouter-incomplete-v1",
                    "status": "incomplete",
                    "reason": "insufficient_job_budget" if exhausted else "worker_pending",
                    "case_timeout_seconds": OPENROUTER_CASE_TIMEOUT_SECONDS,
                    "chat_model": chat_model,
                    "arm": arm["id"],
                    "case": case["id"],
                    "completed_arms": list(arms_report),
                    "returned_cases_in_arm": len(records),
                }
                write_summary_with_digest(Path(args.output), checkpoint, secret_values=secrets_list)
                if exhausted:
                    print("Insufficient job budget for another full case", file=sys.stderr)
                    return 1
                records.append(
                    _run_case_subprocess(
                        payload,
                        out,
                        timeout=OPENROUTER_CASE_TIMEOUT_SECONDS,
                        secret_values=secrets_list,
                    )
                )
            arms_report[arm["id"]] = _score_arm_with_failures(records, cases_by_id, secrets_list)
    summary = {
        "format": "natural-eval-cloud-v1",
        "mode": "openrouter",
        "case_timeout_seconds": OPENROUTER_CASE_TIMEOUT_SECONDS,
        "generated_at": datetime.now(UTC).isoformat(),
        "chat_model": chat_model,
        "embedding_model": OLLAMA_EMBED_MODEL,
        "embedding_dimensions": OLLAMA_EMBED_DIMENSIONS,
        "embedding_digest": OLLAMA_EMBED_DIGEST,
        "cases": list(OPENROUTER_CASES),
        "arms": arms_report,
    }
    write_summary_with_digest(Path(args.output), summary, secret_values=secrets_list)
    return 0 if not _arms_have_failures(arms_report) else 1


def _cmd_qdrant_cloud(args: argparse.Namespace) -> int:
    prefix = validate_collection_prefix(args.prefix)
    qdrant_url = os.environ.get("QDRANT_CLOUD_URL", "")
    qdrant_key = os.environ.get("QDRANT_CLOUD_API_KEY", "")
    if not qdrant_url or not qdrant_key:
        raise SystemExit("QDRANT_CLOUD_URL and QDRANT_CLOUD_API_KEY are required")
    cases = load_dataset_cases(DATASET_DIR, FOCUSED_CASES)
    cases_by_id = {c["id"]: c for c in cases}
    config = {
        "model_mode": "fixture",
        "chat_model": "fixture-chat-v1",
        "extraction": "hermes",
        "extraction_model": None,
        "embedding": "fixture",
        "embedding_model": "fixture-lexical-v1",
        "embedding_dimensions": 128,
        "storage": "cloud",
        "qdrant_url": None,
        "qdrant_key_env": "QDRANT_CLOUD_API_KEY",
        "cloud_isolated": True,
        "context_length": 128000,
        "drain_timeout": 60,
        "request_timeout": 90,
    }
    secrets_list = [qdrant_url, qdrant_key]
    arms_report: dict[str, Any] = {}
    cleanup_report: dict[str, Any] = {
        "prefix": prefix,
        "deleted": [],
        "remaining": [],
        "clean": False,
    }
    output_dir = Path(args.output)
    with closing(_make_qdrant_client(qdrant_url, qdrant_key)) as client:
        try:
            with tempfile.TemporaryDirectory(prefix="nateval-qc-") as tmp:
                for arm in ARMS:
                    records = []
                    for case in cases:
                        cname = build_collection_name(prefix, arm["id"], case["id"])
                        payload = Path(tmp) / f"{arm['id']}-{case['id']}.in.json"
                        out = Path(tmp) / f"{arm['id']}-{case['id']}.out.json"
                        atomic_json(
                            payload,
                            {
                                "host": str(Path(args.host).resolve()),
                                "case": case,
                                "arm": arm,
                                "config": config,
                                "run_id": args.run_id,
                                "collection_name": cname,
                            },
                        )
                        try:
                            records.append(
                                _run_case_subprocess(
                                    payload, out, timeout=300, secret_values=secrets_list
                                )
                            )
                        finally:
                            if client.collection_exists(cname):
                                client.delete_collection(cname)
                    arms_report[arm["id"]] = _score_arm_with_failures(
                        records, cases_by_id, secrets_list
                    )
            nc108_report = run_nc108_stage_faults()
        finally:
            cleanup_report = cleanup_prefixed_collections(client, prefix)
            output_dir.mkdir(parents=True, exist_ok=True)
            serialized_cleanup = json.dumps(cleanup_report, sort_keys=True, indent=2) + "\n"
            assert_no_secrets(serialized_cleanup, secrets_list)
            (output_dir / "cleanup_report.json").write_bytes(serialized_cleanup.encode("utf-8"))

    summary = {
        "format": "natural-eval-cloud-v1",
        "mode": "qdrant-cloud",
        "generated_at": datetime.now(UTC).isoformat(),
        "collection_prefix": prefix,
        "cases": list(FOCUSED_CASES),
        "arms": arms_report,
        "nc108_stage_faults": nc108_report,
        "cleanup": cleanup_report,
    }
    write_summary_with_digest(output_dir, summary, secret_values=secrets_list)
    return 0 if cleanup_report["clean"] and not _arms_have_failures(arms_report) else 1


def _cmd_cleanup(args: argparse.Namespace) -> int:
    prefix = validate_collection_prefix(args.prefix)
    qdrant_url = os.environ.get("QDRANT_CLOUD_URL", "")
    qdrant_key = os.environ.get("QDRANT_CLOUD_API_KEY", "")
    if not qdrant_url or not qdrant_key:
        raise SystemExit("QDRANT_CLOUD_URL and QDRANT_CLOUD_API_KEY are required")
    with closing(_make_qdrant_client(qdrant_url, qdrant_key)) as client:
        report = cleanup_prefixed_collections(client, prefix)
    serialized = json.dumps(report, sort_keys=True, indent=2) + "\n"
    assert_no_secrets(serialized, [qdrant_url, qdrant_key])
    print(serialized, end="")
    return 0 if report["clean"] else 1


def _cmd_case(args: argparse.Namespace) -> int:
    payload = read_json(args.input)
    config = dict(payload["config"])
    if config.get("storage") == "cloud" and not config.get("qdrant_url"):
        config["qdrant_url"] = os.environ.get("QDRANT_CLOUD_URL", "")
    install_network_guard(config)
    api_key = os.environ.get("OPENROUTER_API_KEY") if config["model_mode"] == "real" else None
    record = _run_single_case(
        host=Path(payload["host"]),
        case=payload["case"],
        arm=payload["arm"],
        config=config,
        run_id=payload["run_id"],
        api_key=api_key,
        collection_name=payload.get("collection_name"),
    )
    atomic_json(args.output, record)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser for cloud natural-conversation evaluations."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_or = sub.add_parser("openrouter", help="Run OpenRouter free chat + local Ollama embeddings")
    p_or.add_argument("--host", required=True)
    p_or.add_argument("--output", required=True)
    p_or.add_argument("--run-id", default="local")
    p_or.add_argument("--chat-model", default=DEFAULT_CHAT_MODEL)
    p_or.add_argument("--ollama-url", default="http://127.0.0.1:19134")

    p_qc = sub.add_parser("qdrant-cloud", help="Run focused fixture + NC108 against Qdrant Cloud")
    p_qc.add_argument("--host", required=True)
    p_qc.add_argument("--output", required=True)
    p_qc.add_argument("--run-id", default="local")
    p_qc.add_argument("--prefix", required=True)

    p_clean = sub.add_parser("cleanup", help="Delete leftover collections for a run prefix")
    p_clean.add_argument("--prefix", required=True)

    p_case = sub.add_parser("_case", help=argparse.SUPPRESS)
    p_case.add_argument("--input", required=True)
    p_case.add_argument("--output", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Dispatch CLI subcommands."""
    args = build_parser().parse_args(argv)
    dispatch = {
        "openrouter": _cmd_openrouter,
        "qdrant-cloud": _cmd_qdrant_cloud,
        "cleanup": _cmd_cleanup,
        "_case": _cmd_case,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
