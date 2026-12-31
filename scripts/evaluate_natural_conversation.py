"""Freeze, run, resume, and summarize independent Hermes natural-conversation evaluations."""

import argparse
import concurrent.futures
import gzip
import hashlib
import importlib.metadata
import json
import os
import platform
import queue
import secrets
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path

import portalocker

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.natural_eval.scoring import GATES, aggregate, score_case  # noqa: E402
from scripts.natural_eval.worker import (  # noqa: E402
    atomic_json,
    initial_trace,
    next_profile,
    prepare_profiles,
    read_json,
)

DATA = ROOT / "tests" / "quality" / "natural-conversation-v1"


def now():
    """Return the current UTC timestamp."""
    return datetime.now(UTC).isoformat()


def sha256(path):
    """Hash a file's exact bytes."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git(repo, *args):
    """Run a read-only Git command and return stripped output."""
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE
    ).strip()


def harness_files():
    """List the harness, scoring, and dataset files bound by a freeze."""
    files = [ROOT / "scripts" / "evaluate_natural_conversation.py"]
    files += sorted((ROOT / "scripts" / "natural_eval").glob("*.py"))
    files += [DATA / "development.json", DATA / "holdout.json"]
    return {str(p.relative_to(ROOT)): sha256(p) for p in files}


def load_cases(subset="all"):
    """Load the frozen development and holdout cases for a selected subset."""
    cases = []
    for split in ("development", "holdout"):
        cases.extend(read_json(DATA / f"{split}.json")["cases"])
    cases.sort(key=lambda c: c["id"])
    if subset == "smoke":
        return [c for c in cases if c["smoke"]]
    if subset in ("development", "holdout"):
        return [c for c in cases if c["split"] == subset]
    if subset != "all":
        raise ValueError(f"Unknown subset: {subset}")
    return cases


def probe_json(url, timeout=2):
    """Read a small local service inventory without using environment proxies."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as response:
        return json.loads(response.read(1024 * 1024))


def discover(ollama_url="http://127.0.0.1:11434", qdrant_url="http://127.0.0.1:6333"):
    """Inventory already available local models and services without downloading anything."""
    result = {
        "checked_at": now(),
        "executables": {
            name: shutil.which(name)
            for name in ("ollama", "qdrant", "docker", "podman", "llama-server", "llama-cli")
        },
        "ollama": {"url": ollama_url, "available": False, "models": []},
        "qdrant_server": {"url": qdrant_url, "available": False},
        "model_files": [],
    }
    try:
        data = probe_json(ollama_url.rstrip("/") + "/api/tags")
        result["ollama"].update(
            available=True,
            models=[
                {"name": m.get("name"), "digest": m.get("digest"), "size": m.get("size")}
                for m in data.get("models", [])
            ],
        )
    except Exception as exc:
        result["ollama"]["error"] = f"{type(exc).__name__}: {exc}"
    try:
        data = probe_json(qdrant_url)
        result["qdrant_server"].update(available=True, response=data)
    except Exception as exc:
        result["qdrant_server"]["error"] = f"{type(exc).__name__}: {exc}"
    for directory in (
        Path.home() / ".ollama" / "models",
        Path.home() / ".cache" / "huggingface",
        Path.home() / ".cache" / "fastembed",
    ):
        if directory.exists():
            for pattern in ("*.gguf", "*.safetensors", "*.onnx"):
                result["model_files"].extend(str(p) for p in directory.rglob(pattern))
    result["model_files"] = sorted(result["model_files"])[:100]
    return result


def environment():
    """Record interpreter, dependency, and machine information without credentials."""
    packages = {}
    for name in ("qdrant-client", "httpx", "openai", "psutil", "hermes-plugin-qdrant-memory"):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = None
    return {
        "python": sys.version,
        "executable": sys.executable,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "packages": packages,
    }


def parse_pairs(values):
    """Parse repeated NAME=VALUE command-line arguments."""
    result = {}
    for value in values or []:
        if "=" not in value:
            raise ValueError(f"Expected NAME=VALUE: {value}")
        key, item = value.split("=", 1)
        result[key] = item
    return result


def revision(repo, ref):
    """Resolve a Git reference to a full commit identifier."""
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")


def default_config():
    """Return the deterministic fixture benchmark configuration."""
    return {
        "model_mode": "fixture",
        "chat_model": "fixture-chat-v1",
        "extraction": "hermes",
        "extraction_model": None,
        "embedding": "fixture",
        "embedding_model": "fixture-lexical-v1",
        "embedding_dimensions": 128,
        "storage": "embedded",
        "qdrant_url": None,
        "context_length": 128000,
        "process_mode": "fork",
        "drain_timeout": 60,
        "request_timeout": 120,
    }


def lane_problem(config, host):
    """Return a reason a lane cannot run, without substituting another configuration."""
    if not host or not Path(host).is_dir():
        return "Hermes host checkout is missing"
    if config["storage"] in ("server", "cloud"):
        if not config.get("qdrant_url"):
            return f"No isolated Qdrant {config['storage']} endpoint was configured"
        if config["storage"] == "cloud":
            if not config.get("cloud_isolated"):
                return "Qdrant Cloud requires explicit confirmation of an isolated test cluster"
            if not os.environ.get(config.get("qdrant_key_env", "QDRANT_API_KEY")):
                return "Qdrant Cloud credential environment variable is missing"
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(config["qdrant_url"].rstrip("/") + "/readyz", timeout=5) as response:
                if response.status != 200:
                    return f"Qdrant {config['storage']} readiness check failed"
        except Exception as exc:
            return f"Qdrant {config['storage']} is unavailable: {type(exc).__name__}"
    if config["embedding"] != "fixture":
        try:
            tags = probe_json(config["embedding_url"].rstrip("/") + "/api/tags")
            names = {m.get("name") for m in tags.get("models", [])}
            if config["embedding_model"] not in names:
                return f"Ollama embedding model is not installed: {config['embedding_model']}"
        except Exception as exc:
            return f"Ollama embedding service is unavailable: {type(exc).__name__}"
    if config["model_mode"] == "real":
        if not config.get("chat_url") or not config.get("chat_model"):
            return "Real chat endpoint and model identifier are required"
        try:
            request = urllib.request.Request(config["chat_url"].rstrip("/") + "/models")
            key_env = config.get("chat_key_env")
            if key_env:
                key = os.environ.get(key_env)
                if not key:
                    return f"Chat credential environment variable is missing: {key_env}"
                request.add_header("Authorization", "Bearer " + key)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=5) as response:
                data = json.loads(response.read(1024 * 1024))
            names = {m.get("id") for m in data.get("data", [])}
            if config["chat_model"] not in names:
                return f"Chat model is not available: {config['chat_model']}"
        except Exception as exc:
            return f"Real chat service is unavailable: {type(exc).__name__}"
        extraction_url = config.get("extraction_url")
        extraction_model = config.get("extraction_model")
        if extraction_url and extraction_model:
            try:
                data = probe_json(extraction_url.rstrip("/") + "/models", timeout=5)
                names = {m.get("id") for m in data.get("data", [])}
                if extraction_model not in names:
                    return f"Extraction model is not available: {extraction_model}"
            except Exception as exc:
                return f"Real extraction service is unavailable: {type(exc).__name__}"
    return None


def freeze(args):
    """Freeze inputs, source revisions, environment, and acceptance gates before execution."""
    out = Path(args.output).resolve()
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"Refusing to overwrite an existing experiment: {out}")
    out.mkdir(parents=True, exist_ok=True)
    hosts = parse_pairs(args.host)
    sources = {
        "A": None,
        "B": args.release,
        "C": args.main,
        "D": args.candidate,
    }
    resolved = {}
    for arm, ref in sources.items():
        if ref is None:
            resolved[arm] = None
            continue
        candidate_path = Path(ref)
        repo = ROOT
        if candidate_path.is_dir():
            repo = candidate_path.resolve()
            ref = "HEAD"
        resolved[arm] = {"repository": str(repo), "commit": revision(repo, ref), "ref": ref}

    if args.matrix:
        specifications = read_json(args.matrix)["lanes"]
    else:
        specifications = []
        for host_name in hosts:
            for arm in ("A", "B", "C", "D"):
                specifications.append({"id": f"{host_name}-{arm}", "host": host_name, "arm": arm})

    cases = load_cases(args.subset)
    lanes = []
    seen = set()
    for spec in specifications:
        lane_id = spec["id"]
        if not lane_id or any(
            c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
            for c in lane_id
        ):
            raise ValueError(f"Invalid lane identifier: {lane_id}")
        if lane_id in seen:
            raise ValueError(f"Duplicate lane identifier: {lane_id}")
        seen.add(lane_id)
        arm = spec["arm"]
        if arm not in sources:
            raise ValueError(f"Unknown comparison arm: {arm}")
        config = {**default_config(), **spec.get("config", {})}
        if config["model_mode"] not in ("fixture", "real"):
            raise ValueError("model_mode must be fixture or real")
        if config["embedding"] not in ("fixture", "ollama"):
            raise ValueError("embedding must be fixture or ollama")
        if config["extraction"] not in ("hermes", "runtime-local"):
            raise ValueError("extraction must be hermes or runtime-local")
        if config["storage"] not in ("embedded", "server", "cloud"):
            raise ValueError("storage must be embedded, server, or cloud")
        if config["process_mode"] not in ("fork", "exec"):
            raise ValueError("process_mode must be fork or exec")
        if config["model_mode"] == "fixture" and not str(config["chat_model"]).startswith(
            "fixture-"
        ):
            raise ValueError("Fixture chat models must use a fixture- identifier")
        host_name = spec["host"]
        host = hosts.get(host_name)
        host_info = None
        if host:
            host_path = Path(host).resolve()
            host_info = {
                "name": host_name,
                "path": str(host_path),
                "commit": revision(host_path, "HEAD"),
                "dirty": bool(git(host_path, "status", "--porcelain", "--untracked-files=no")),
            }
        source = resolved[arm]
        problem = None
        if arm != "A" and source is None:
            problem = "Candidate optimization was not provided"
        elif host_info and host_info["dirty"]:
            problem = "Hermes host checkout has tracked modifications"
        else:
            problem = lane_problem(config, host)
        selected = cases
        if spec.get("subset"):
            selected = load_cases(spec["subset"])
        lane = {
            "id": lane_id,
            "arm": arm,
            "host": host_info,
            "runtime": source,
            "config": config,
            "evidence": {
                "host": "real Hermes Native",
                "chat_and_extraction": (
                    "real model" if config["model_mode"] == "real" else "deterministic fixture"
                ),
                "embedding": (
                    "deterministic fixture" if config["embedding"] == "fixture" else "real model"
                ),
                "storage": {
                    "embedded": "embedded Qdrant",
                    "server": "Qdrant Server",
                    "cloud": "Qdrant Cloud",
                }[config["storage"]],
            },
            "unavailable": problem,
            "cases": [c["id"] for c in selected],
        }
        if config["embedding"] == "ollama" and not problem:
            tags = probe_json(config["embedding_url"].rstrip("/") + "/api/tags")
            lane["embedding_digest"] = next(
                (
                    m.get("digest")
                    for m in tags.get("models", [])
                    if m.get("name") == config["embedding_model"]
                ),
                None,
            )
        lanes.append(lane)

    if not 1 <= args.workers <= 2:
        raise ValueError("workers must be between 1 and 2")
    manifest = {
        "format": "natural-conversation-experiment-v1",
        "run_id": uuid.uuid4().hex,
        "frozen_at": now(),
        "harness_commit": revision(ROOT, "HEAD"),
        "harness_dirty": bool(git(ROOT, "status", "--porcelain", "--untracked-files=no")),
        "files": harness_files(),
        "gates": GATES,
        "limits": {
            "workers": args.workers,
            "case_timeout_seconds": args.case_timeout,
            "total_timeout_seconds": args.total_timeout,
            "max_process_rss_mb": args.max_rss_mb,
            "min_disk_free_mb": args.min_disk_mb,
        },
        "environment": environment(),
        "inventory": discover(),
        "lanes": lanes,
    }
    atomic_json(out / "manifest.json", manifest)
    (out / "manifest.sha256").write_text(sha256(out / "manifest.json") + "\n", encoding="utf-8")
    print(f"Frozen {len(lanes)} lanes in {out / 'manifest.json'}")
    for lane in lanes:
        print(f"  {lane['id']}: {lane['unavailable'] or 'ready'} ({len(lane['cases'])} cases)")


def verify(out):
    """Verify that the manifest and all frozen evaluation inputs are unchanged."""
    out = Path(out)
    manifest_path = out / "manifest.json"
    if sha256(manifest_path) != (out / "manifest.sha256").read_text().strip():
        raise RuntimeError("Frozen manifest was modified")
    manifest = read_json(manifest_path)
    if manifest["files"] != harness_files():
        raise RuntimeError("Harness, scoring, or dataset changed after freezing")
    if manifest["gates"] != GATES:
        raise RuntimeError("Acceptance gates changed after freezing")
    for lane in manifest["lanes"]:
        host = lane["host"]
        if host and not lane["unavailable"]:
            if revision(host["path"], "HEAD") != host["commit"]:
                raise RuntimeError(f"Hermes host changed after freezing: {host['path']}")
            if git(host["path"], "status", "--porcelain", "--untracked-files=no"):
                raise RuntimeError(f"Hermes host has tracked modifications: {host['path']}")
    return manifest


def export_source(out, runtime):
    """Export an immutable Runtime source tree for evaluation."""
    if runtime is None:
        return None
    destination = Path(out) / "sources" / runtime["commit"]
    marker = destination / ".export-complete"
    if marker.exists():
        return str(destination)
    destination.mkdir(parents=True, exist_ok=True)
    archive = subprocess.Popen(
        ["git", "-C", runtime["repository"], "archive", runtime["commit"]],
        stdout=subprocess.PIPE,
    )
    try:
        subprocess.run(["tar", "-x", "-C", str(destination)], stdin=archive.stdout, check=True)
    finally:
        archive.stdout.close()
    if archive.wait() != 0:
        raise RuntimeError("Failed to export Runtime source")
    marker.write_text(runtime["commit"] + "\n", encoding="utf-8")
    return str(destination)


def clean_environment(base, configs):
    """Build a credential-minimal environment for host worker processes."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "HOME": str(base),
        "HERMES_HOME": str(base),
        "HERMES_RUNTIME_DIR": str(Path(base) / "runtime"),
        "TMPDIR": str(base),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "UV_NO_CONFIG": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "NO_COLOR": "1",
        "OPENAI_API_KEY": secrets.token_urlsafe(24),
    }
    for config in configs:
        for field in ("chat_key_env", "extraction_key_env", "qdrant_key_env"):
            name = config.get(field)
            if name and name in os.environ:
                env[name] = os.environ[name]
        if config.get("storage") == "cloud" and "QDRANT_API_KEY" in os.environ:
            env["QDRANT_API_KEY"] = os.environ["QDRANT_API_KEY"]
    return env


class Worker:
    """Manage one persistent host worker and its isolated phase processes."""

    def __init__(self, host, mode, configs):
        """Start a worker with a neutral disposable environment."""
        self.base = Path(tempfile.mkdtemp(prefix="natural-worker-"))
        env = clean_environment(self.base, configs)
        env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(host)])
        self.log_path = self.base / "worker-output"
        self.log = self.log_path.open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "scripts.natural_eval.worker",
                "--host",
                str(host),
                "--mode",
                mode,
            ],
            cwd=str(ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
        self.child = None
        try:
            message = self.receive(time.monotonic() + 180)
            if not message.get("ready"):
                raise RuntimeError(f"Worker did not start: {message}")
        except BaseException:
            self.close()
            raise

    def receive(self, deadline, monitor=None):
        """Receive one protocol message while enforcing time and resource limits."""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Evaluation phase exceeded its time limit")
            if monitor:
                monitor()
            ready, _, _ = select.select([self.process.stdout], [], [], min(0.5, remaining))
            if ready:
                line = self.process.stdout.readline()
                if not line:
                    raise RuntimeError("Evaluation worker exited unexpectedly")
                return json.loads(line)

    def run(self, job_path, log_path, deadline, max_rss_mb):
        """Run one phase and return its exit status."""
        self.process.stdin.write(json.dumps({"job": str(job_path), "log": str(log_path)}) + "\n")
        self.process.stdin.flush()
        started = self.receive(deadline)
        self.child = started["started"]

        def monitor():
            """Stop a phase whose process tree exceeds the memory limit."""
            rss = process_tree_rss(self.child)
            if rss > max_rss_mb * 1024 * 1024:
                raise MemoryError(
                    f"Evaluation phase used {rss // (1024 * 1024)} MiB; limit {max_rss_mb} MiB"
                )

        result = self.receive(deadline, monitor)
        self.child = None
        return result["exit"]

    def close(self):
        """Terminate this worker and any remaining child processes."""
        for pid in (self.child, self.process.pid if self.process else None):
            if pid:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        for stream in (self.process.stdin, self.process.stdout, self.log):
            try:
                stream.close()
            except OSError:
                pass
        shutil.rmtree(self.base, ignore_errors=True)


def process_tree_rss(pid):
    """Measure resident memory of a Linux process and its descendants."""
    if not pid:
        return 0
    total = 0
    pending = [pid]
    seen = set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        try:
            for line in Path(f"/proc/{current}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    total += int(line.split()[1]) * 1024
            children = Path(f"/proc/{current}/task/{current}/children").read_text().split()
            pending.extend(int(child) for child in children)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return total


def result_path(out, lane, case_id):
    """Return the durable result path for one scheduled case."""
    return Path(out) / "results" / lane["id"] / f"{case_id}.json"


def base_record(lane, case):
    """Create the common accounting fields for a case result."""
    return {
        "lane": lane["id"],
        "arm": lane["arm"],
        "case": case["id"],
        "category": case["category"],
        "split": case["split"],
        "smoke": case["smoke"],
        "facts": case["facts"],
        "executed": False,
        "expected_questions": [
            {"kind": s["kind"], "answerable": bool(s["expected"])}
            for s in case["steps"]
            if s["op"] == "ask"
        ],
    }


def cleanup_remote(config, work):
    """Delete only the unique remote collections created for this disposable scenario."""
    if config["storage"] == "embedded":
        return []
    errors = []
    for path in (Path(work) / "profiles").glob("*/qdrant-memory.json"):
        try:
            collection = read_json(path)["qdrant"]["collection"]
            if not collection.startswith("natural_"):
                raise RuntimeError("Refusing to delete a collection not owned by this evaluation")
            headers = {}
            if config["storage"] == "cloud":
                key = os.environ.get(config.get("qdrant_key_env", "QDRANT_API_KEY"))
                if key:
                    headers["api-key"] = key
            request = urllib.request.Request(
                config["qdrant_url"].rstrip("/") + "/collections/" + collection,
                method="DELETE",
                headers=headers,
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=10):
                pass
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                errors.append(f"HTTP {exc.code}")
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
    return errors


class Slot:
    """Keep a reusable worker for a sequence of cases on the same host."""

    def __init__(self):
        """Initialize an empty worker slot."""
        self.worker = None
        self.key = None

    def get(self, lane):
        """Return a compatible worker, starting one if necessary."""
        config = lane["config"]
        key = (
            lane["host"]["path"],
            config["process_mode"],
            json.dumps(
                {
                    k: config.get(k)
                    for k in ("chat_key_env", "extraction_key_env", "qdrant_key_env", "storage")
                },
                sort_keys=True,
            ),
        )
        if self.worker is None or self.key != key:
            self.close()
            self.worker = Worker(lane["host"]["path"], config["process_mode"], [config])
            self.key = key
        return self.worker

    def close(self):
        """Close the slot's current worker."""
        if self.worker is not None:
            self.worker.close()
        self.worker = None
        self.key = None


def execute_case(out, manifest, lane, case, source, slot, global_deadline):
    """Execute all phases of one case and persist a single original outcome."""
    record = base_record(lane, case)
    record.update(executed=True, started_at=now())
    path = result_path(out, lane, case["id"])
    started_path = path.with_suffix(".started")
    atomic_json(started_path, {"started_at": record["started_at"], "case": case["id"]})
    work = Path(tempfile.mkdtemp(prefix="natural-case-"))
    trace = initial_trace()
    config = lane["config"]
    limits = manifest["limits"]
    deadline = min(time.monotonic() + limits["case_timeout_seconds"], global_deadline)
    log = work / "host-output"
    try:
        prepare_profiles(work, case, {**lane, "source": source}, config)
        worker = slot.get(lane)
        index = 0
        profile = next_profile(case, 0, "main")
        phase = 0
        while index < len(case["steps"]):
            profile = next_profile(case, index, profile)
            output = work / f"phase-{phase}.json"
            job = {
                "run_id": manifest["run_id"],
                "case": case,
                "lane": {**lane, "source": source},
                "config": config,
                "work": str(work),
                "profile": profile,
                "start": index,
                "trace": trace,
                "output": str(output),
            }
            job_path = work / f"job-{phase}.json"
            atomic_json(job_path, job)
            code = worker.run(job_path, log, deadline, limits["max_process_rss_mb"])
            if not output.exists():
                raise RuntimeError(f"Host phase exited with code {code} without a result")
            result = read_json(output)
            trace = result["trace"]
            if code != 0 or not result["ok"]:
                error = trace.get("error", {})
                raise RuntimeError(
                    f"{error.get('type', 'HostError')}: {error.get('message', f'exit {code}')}"
                )
            if result["next"] <= index:
                raise RuntimeError("Host phase made no progress")
            index = result["next"]
            phase += 1
        try:
            score = score_case(case, trace)
        except Exception as exc:
            record.update(status="unscorable", error=f"{type(exc).__name__}: {exc}")
        else:
            answers = [q.get("answer") for q in trace["questions"]]
            if any(not isinstance(a, str) or not a.strip() for a in answers):
                record.update(
                    status="unscorable", error="Hermes returned an empty final answer", score=score
                )
            else:
                record.update(status="scored", score=score)
    except Exception as exc:
        record.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        if isinstance(exc, (TimeoutError, MemoryError)) or (
            slot.worker is not None and slot.worker.process.poll() is not None
        ):
            slot.close()
        elif slot.worker is not None and slot.worker.child is not None:
            slot.close()
    finally:
        if log.exists():
            content = log.read_text(encoding="utf-8", errors="replace")
            if content and record.get("status") != "scored":
                record["host_output_tail"] = content[-6000:]
        cleanup_errors = cleanup_remote(config, work)
        if cleanup_errors:
            record["cleanup_errors"] = cleanup_errors
        shutil.rmtree(work, ignore_errors=True)
    record["trace"] = trace
    record["finished_at"] = now()
    atomic_json(path, record)
    started_path.unlink(missing_ok=True)
    return record


def read_results(out, lane):
    """Read all persisted original results for a lane."""
    directory = Path(out) / "results" / lane["id"]
    if not directory.exists():
        return []
    return [read_json(p) for p in sorted(directory.glob("NC*.json"))]


def summarize(out, manifest):
    """Build lane, split, smoke, and category summaries from original results."""
    summary = {
        "format": "natural-conversation-summary-v1",
        "run_id": manifest["run_id"],
        "manifest_sha256": sha256(Path(out) / "manifest.json"),
        "generated_at": now(),
        "lanes": {},
    }
    for lane in manifest["lanes"]:
        records = read_results(out, lane)
        data = aggregate(records, len(lane["cases"]))
        data["arm"] = lane["arm"]
        data["evidence"] = lane["evidence"]
        data["unavailable"] = lane["unavailable"]
        data["splits"] = {}
        cases = {c["id"]: c for c in load_cases()}
        for split in ("development", "holdout", "smoke"):
            ids = {
                cid
                for cid in lane["cases"]
                if (cases[cid]["smoke"] if split == "smoke" else cases[cid]["split"] == split)
            }
            if ids:
                subset = aggregate([r for r in records if r["case"] in ids], len(ids))
                data["splits"][split] = {
                    "counts": subset["counts"],
                    "metrics": subset["metrics"],
                    "gates": subset["gates"],
                }
        categories = {}
        for cid in lane["cases"]:
            category = cases[cid]["category"]
            categories.setdefault(category, {"scheduled": 0, "scored": 0, "passed": 0, "failed": 0})
            categories[category]["scheduled"] += 1
        for record in records:
            row = categories[record["category"]]
            if record["status"] == "scored":
                row["scored"] += 1
                row["passed"] += int(record["score"]["passed"])
            elif record["status"] == "failed":
                row["failed"] += 1
        data["categories"] = categories
        summary["lanes"][lane["id"]] = data
    atomic_json(Path(out) / "summary.json", summary)
    return summary


def run(args):
    """Run or resume a frozen experiment without repeating previously attempted cases."""
    out = Path(args.output).resolve()
    manifest = verify(out)
    lock_stream = (out / "run.lock").open("a+")
    try:
        portalocker.lock(lock_stream, portalocker.LOCK_EX | portalocker.LOCK_NB)
    except portalocker.exceptions.LockException:
        raise SystemExit("Another process is running this experiment") from None

    cases = {c["id"]: c for c in load_cases()}
    limits = manifest["limits"]
    deadline = time.monotonic() + limits["total_timeout_seconds"]
    stop = threading.Event()
    stop_reasons = []
    journal_lock = threading.Lock()

    def journal(event):
        """Append and synchronize an experiment accounting event."""
        with journal_lock:
            with (out / "journal.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"at": now(), **event}, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())

    existing = any((out / "results").glob("*/*")) if (out / "results").exists() else False
    if existing and not args.resume:
        raise SystemExit(
            "Experiment already has results; use --resume to continue unattempted cases"
        )
    journal({"event": "resume" if args.resume else "start"})

    tasks = queue.Queue()
    sources = {}
    for lane in manifest["lanes"]:
        problem = lane["unavailable"]
        if not problem:
            problem = lane_problem(lane["config"], lane["host"]["path"])
        if not problem and lane["runtime"]:
            sources[lane["id"]] = export_source(out, lane["runtime"])
        for cid in lane["cases"]:
            case = cases[cid]
            path = result_path(out, lane, cid)
            if path.exists():
                continue
            started = path.with_suffix(".started")
            if started.exists():
                record = base_record(lane, case)
                record.update(
                    status="failed",
                    executed=True,
                    error="Previous attempt was interrupted; original attempt retained",
                    finished_at=now(),
                )
                atomic_json(path, record)
                started.unlink()
                journal({"event": "interrupted", "lane": lane["id"], "case": cid})
                continue
            if problem:
                record = base_record(lane, case)
                record.update(status="skipped", reason=problem, finished_at=now())
                atomic_json(path, record)
                continue
            tasks.put((lane, case))

    def consume():
        """Execute queued cases serially within one worker slot."""
        slot = Slot()
        try:
            while not stop.is_set():
                try:
                    lane, case = tasks.get_nowait()
                except queue.Empty:
                    break
                reason = None
                if time.monotonic() >= deadline:
                    reason = "Total experiment time limit reached"
                elif shutil.disk_usage(out).free < limits["min_disk_free_mb"] * 1024 * 1024:
                    reason = "Disk space fell below the frozen minimum"
                if reason:
                    stop_reasons.append(reason)
                    stop.set()
                    break
                record = execute_case(
                    out, manifest, lane, case, sources.get(lane["id"]), slot, deadline
                )
                journal(
                    {
                        "event": "result",
                        "lane": lane["id"],
                        "case": case["id"],
                        "status": record["status"],
                    }
                )
                print(
                    f"{lane['id']} {case['id']} {record['status']}"
                    + (
                        f" pass={record['score']['passed']}"
                        if record["status"] == "scored"
                        else f" {record.get('error', '')}"
                    ),
                    flush=True,
                )
        finally:
            slot.close()

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=limits["workers"]) as pool:
            futures = [pool.submit(consume) for _ in range(limits["workers"])]
            for future in futures:
                future.result()
    finally:
        journal({"event": "stop", "remaining": tasks.qsize(), "reasons": stop_reasons})
        summary = summarize(out, manifest)
        portalocker.unlock(lock_stream)
        lock_stream.close()
    for lane_id, data in summary["lanes"].items():
        print(lane_id, json.dumps(data["counts"], sort_keys=True))


def archive(args):
    """Create a compact, reproducible archive of per-case evidence."""
    out = Path(args.output).resolve()
    manifest = read_json(out / "manifest.json")
    destination = Path(args.destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("manifest.json", "manifest.sha256", "summary.json", "journal.jsonl"):
        source = out / name
        if source.exists():
            shutil.copy2(source, destination / name)
    for lane in manifest["lanes"]:
        records = read_results(out, lane)
        if not records:
            continue
        path = destination / f"{lane['id']}.jsonl.gz"
        with path.open("wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as stream:
                for record in records:
                    stream.write(
                        (
                            json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                        ).encode()
                    )
    print(f"Archived experiment to {destination}")


def main():
    """Parse command-line arguments and dispatch the requested operation."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("discover", help="Check existing local models and services")
    p.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    p.add_argument("--qdrant-url", default="http://127.0.0.1:6333")

    p = sub.add_parser("freeze", help="Freeze an experiment before running it")
    p.add_argument("--output", required=True)
    p.add_argument("--host", action="append", default=[], help="Host name=Hermes checkout")
    p.add_argument("--release", default="v0.8.1")
    p.add_argument("--main", default="main")
    p.add_argument("--candidate", help="Candidate commit or Git checkout")
    p.add_argument("--matrix", help="JSON file defining evaluation lanes")
    p.add_argument("--subset", choices=("all", "smoke", "development", "holdout"), default="all")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--case-timeout", type=float, default=180)
    p.add_argument("--total-timeout", type=float, default=7200)
    p.add_argument("--max-rss-mb", type=int, default=4096)
    p.add_argument("--min-disk-mb", type=int, default=1024)

    p = sub.add_parser("run", help="Run a frozen experiment")
    p.add_argument("--output", required=True)
    p.add_argument("--resume", action="store_true")

    p = sub.add_parser("report", help="Regenerate a summary from original case results")
    p.add_argument("--output", required=True)

    p = sub.add_parser("archive", help="Archive compressed per-case evidence")
    p.add_argument("--output", required=True)
    p.add_argument("--destination", required=True)

    args = parser.parse_args()
    if args.command == "discover":
        print(json.dumps(discover(args.ollama_url, args.qdrant_url), indent=2))
    elif args.command == "freeze":
        freeze(args)
    elif args.command == "run":
        run(args)
    elif args.command == "report":
        out = Path(args.output).resolve()
        print(json.dumps(summarize(out, verify(out)), indent=2))
    elif args.command == "archive":
        archive(args)


if __name__ == "__main__":
    main()
