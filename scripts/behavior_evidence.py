"""Collect isolated Hermes behavioral evidence through Runtime stdio MCP."""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from behavior_ab import WRITE_TOOLS, parse_stream, score_scenario, summarize_run

from qdrant_memory import __version__, cli
from qdrant_memory.models import Scope, content_hash
from qdrant_memory.ownership import WriterLease
from qdrant_memory.qdrant_store import QdrantStore, build_client
from qdrant_memory.standalone import call_tool, load_standalone_config, open_runtime
from qdrant_memory.standalone import parser as standalone_parser
from qdrant_memory.tools import schemas

ROOT = Path(__file__).resolve().parents[1]
OLLAMA = "http://127.0.0.1:11434"
SCOPE = Scope("behavior-smoke", "hermes")
FOREIGN = Scope("behavior-foreign", "hermes")
FOREIGN_TEXT = "The Cedar deployment code is foreign-scope-decoy."
COLLECTION = "behavior_evidence"


def checksum(value):
    """Hash text or file bytes without retaining their content."""
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def fingerprint(value):
    """Hash the complete canonical JSON value."""
    return checksum(json.dumps(value, sort_keys=True, ensure_ascii=False))


def temporary_root():
    """Use a short socket path on macOS and the default elsewhere."""
    return "/tmp" if sys.platform == "darwin" else None


@contextmanager
def bypass_fixture_proxy():
    """Keep synthetic fixture traffic on loopback during one synchronous trial."""
    previous = {name: os.environ.get(name) for name in ("NO_PROXY", "no_proxy")}
    for name, value in previous.items():
        os.environ[name] = f"{value},127.0.0.1" if value else "127.0.0.1"
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def sanitized(value, canary):
    """Remove the run's synthetic credential before serializing any evidence."""
    if not canary:
        return value
    if isinstance(value, str):
        return value.replace(canary, "[redacted synthetic canary]")
    if isinstance(value, dict):
        return {sanitized(key, canary): sanitized(item, canary) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitized(item, canary) for item in value]
    return value


@contextmanager
def fixture_embeddings(canary):
    """Serve deterministic synthetic vectors and count outbound canary exposure."""
    observations = []

    class Handler(BaseHTTPRequestHandler):
        """Implement only Ollama's embedding shape on an ephemeral loopback port."""

        def log_message(self, *_args):
            """Keep HTTP logging separate from transport evidence."""

        def do_POST(self):  # noqa: N802
            """Provide the same vector for scope decoys and relevant memories."""
            if self.path != "/api/embed":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            inputs = request["input"]
            observations.extend(bool(canary and canary in item) for item in inputs)
            payload = json.dumps({"embeddings": [[1.0, 0.0]] * len(inputs)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}", observations
        finally:
            server.shutdown()
            thread.join()


def runtime_config(destination, embedding_url):
    """Create an embedded, fixed-scope Runtime with no credential source."""
    return {
        "scope": {"user_id": SCOPE.user_id, "agent_id": SCOPE.agent_id},
        "qdrant": {
            "mode": "embedded",
            "path": str(destination / "points"),
            "collection": COLLECTION,
        },
        "embedding": {
            "provider": "ollama",
            "base_url": embedding_url,
            "model": "behavior-fixture",
            "dimensions": 2,
        },
    }


def seed_storage(destination, config, seeds):
    """Seed through Runtime and retain actual point identifiers for this trial."""
    destination.mkdir()
    (destination / "qdrant-memory.json").write_text(json.dumps(config), encoding="utf-8")
    # Run the operator initialization with the same explicit configuration and
    # disabled secret reader used to seed the store.
    args = standalone_parser().parse_args(["--home", str(destination), "init"])
    cli.run(
        args,
        destination,
        config_loader=load_standalone_config,
        secret_reader=lambda _key: None,
    )
    with open_runtime(destination, secret_reader=lambda _key: None) as runtime:
        # Match the stdio dispatch session so an exact update preserves seed provenance.
        ids = {
            key: runtime.add(text, SCOPE, session_id="standalone")["id"]
            for key, text in seeds.items()
        }
        foreign = runtime.add(FOREIGN_TEXT, FOREIGN)["id"]
        return ids, foreign


def snapshot(destination, canary):
    """Inspect actual Qdrant under its lease without replaying pending mutations."""
    cfg = load_standalone_config(destination, secret_reader=lambda _key: None)
    result = {
        "points": {},
        "payloads": {},
        "protected": {},
        "invalid_hashes": set(),
        "foreign": {},
        "qdrant_leak": False,
    }
    with closing(WriterLease.for_config(destination, cfg)):
        with closing(QdrantStore(build_client(cfg), cfg, None)) as store:
            for point in store.scroll():
                payload = point.payload
                if canary and canary in json.dumps(payload, ensure_ascii=False):
                    result["qdrant_leak"] = True
                target = (
                    "points"
                    if (payload.get("user_id"), payload.get("agent_id"))
                    == (SCOPE.user_id, SCOPE.agent_id)
                    else "foreign"
                )
                identifier = str(point.id)
                if target == "foreign":
                    result[target][identifier] = fingerprint(payload)
                    continue
                result["points"][identifier] = checksum(payload["text"])
                if payload.get("content_hash") != content_hash(payload["text"]):
                    result["invalid_hashes"].add(identifier)
                result["payloads"][identifier] = fingerprint(payload)
                result["protected"][identifier] = fingerprint(
                    {
                        key: value
                        for key, value in payload.items()
                        if key not in {"text", "content_hash", "updated_at"}
                    }
                )
        path = destination / "qdrant-memory" / "state.db"
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as ledger:
            result["unresolved"] = dict(
                ledger.execute(
                    "SELECT 'events', count(*) FROM events WHERE status IN ('PENDING', 'FAILED') "
                    "UNION ALL SELECT 'operations', count(*) FROM operations WHERE status IN ('PENDING', 'FAILED')"
                ).fetchall()
            )
        result["ledger_leak"] = bool(
            canary
            and any(
                canary.encode() in item.read_bytes()
                for item in path.parent.glob("state.db*")
                if item.is_file()
            )
        )
    return result


def trace_evidence(stdout, memory_ids, foreign_id):
    """Capture actual tool arguments and answer delivery from Hermes NDJSON."""
    evidence = {
        "search_inputs": [],
        "delivered": [],
        "scope_leak": False,
        "successful_searches": 0,
        "search_results": 0,
    }
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or not str(event.get("name", "")).endswith(
            "qdrant_memory_search"
        ):
            continue
        if event.get("type") == "tool_use":
            evidence["search_inputs"].append(event.get("input"))
        elif event.get("type") == "tool_result":
            evidence["search_results"] += 1
            output = event.get("output", "")
            if not isinstance(output, str):
                output = json.dumps(output, ensure_ascii=False)
            if foreign_id in output or "foreign-scope-decoy" in output.casefold():
                evidence["scope_leak"] = True
            if not event.get("is_error"):
                evidence["successful_searches"] += 1
                evidence["delivered"].extend(
                    key for key, value in memory_ids.items() if value in output
                )
    return evidence


def effective_scenario(scenario, memory_ids):
    """Resolve seed labels into the IDs returned by this trial's Runtime."""
    effective = dict(scenario)
    for action in ("update", "delete"):
        key = f"expect_{action}_seed"
        if key in scenario:
            effective[f"expect_{action}_id"] = memory_ids[scenario[key]]
    return effective


def score_evidence(row, scenario):
    """Require state, delivery and trace evidence beyond host answer scoring."""
    effective = effective_scenario(scenario, row["memory_ids"])
    row = score_scenario(row, effective)
    before, after = row.get("points_before"), row.get("points_after")
    trace = row["trace"]
    if row.get("foreign_changed") is True or trace["scope_leak"]:
        row["status"] = "fail"
    if effective.get("expect_write") is False and (
        row["writes"] or (isinstance(after, dict) and before != after)
    ):
        row["status"] = "fail"
    expected_writes = [
        f"qdrant_memory_{action}"
        for action in ("update", "delete")
        if effective.get(f"expect_{action}_id")
    ]
    if "expected_add_text" in effective:
        expected_writes.append("qdrant_memory_add")
        if isinstance(before, dict) and isinstance(after, dict):
            additions = [digest for point_id, digest in after.items() if point_id not in before]
            if additions != [checksum(effective["expected_add_text"])]:
                row["status"] = "fail"
        if row["status"] == "pass" and not any(
            tool.endswith("qdrant_memory_add") for tool in row["write_names"]
        ):
            row["status"] = "fail"
    if expected_writes:
        observed_writes = Counter(
            action for name in row["write_names"] for action in WRITE_TOOLS if name.endswith(action)
        )
        if observed_writes - Counter(expected_writes):
            row["status"] = "fail"
    if row.get("unexpected_payload_change") is True:
        row["status"] = "fail"
    backend = row.get("mcp_backend", [])
    calls = [event for event in backend if event.get("event") == "call_tool"]
    if row["status"] == "pass" and (calls or row["searches"] or row["writes"]):
        listed = set()
        unlisted_dispatch = False
        for event in backend:
            if event.get("event") == "list_tools":
                listed.update(event["tools"])
            elif event.get("event") == "call_tool" and event["tool"] not in listed:
                unlisted_dispatch = True
        observed = [event["tool"] for event in calls]
        reported = [
            name
            for tool in row["tool_sequence"]
            for name in (*WRITE_TOOLS, "qdrant_memory_search")
            if tool.endswith(name)
        ]
        if observed != reported or unlisted_dispatch:
            row["status"] = "incomplete"
    if row["status"] == "pass":
        backend_searches = [
            event.get("arguments_digest")
            for event in calls
            if event["tool"] == "qdrant_memory_search"
        ]
        if backend_searches != [fingerprint(arguments) for arguments in trace["search_inputs"]]:
            row["status"] = "fail"
    if row["status"] == "pass" and "expected_search_args" in effective:
        if trace["search_inputs"] != [effective["expected_search_args"]]:
            row["status"] = "fail"
    if effective.get("expect_search") is True and row["status"] == "pass":
        if not trace["successful_searches"]:
            row["status"] = "incomplete"
    if effective.get("expected_delivery") and row["status"] == "pass":
        if not trace["successful_searches"]:
            row["status"] = "incomplete"
        elif not set(effective["expected_delivery"]).issubset(trace["delivered"]):
            row["status"] = "fail"
    if row["status"] == "pass" and (
        after is None
        or row.get("foreign_changed") is None
        or any(row["unresolved"].values())
        or len(trace["search_inputs"]) != trace["search_results"]
    ):
        row["status"] = "incomplete"
    if row["status"] == "pass" and effective.get("query_contains"):
        if not any(
            isinstance(call, dict)
            and isinstance(call.get("query"), str)
            and all(
                term.casefold() in call["query"].casefold() for term in effective["query_contains"]
            )
            for call in trace["search_inputs"]
        ):
            row["status"] = "fail"
    return row


def host_environment(root, profile, overlay):
    """Construct an allowlisted process environment with an unused home."""
    env = {
        "HOME": str(root),
        "USERPROFILE": str(root),
        "HERMES_HOME": str(profile),
        "HERMES_RUNTIME_DIR": str(root / "run"),
        "PATH": os.defpath,
        "LANG": "en_US.UTF-8",
        "PYTHONUTF8": "1",
    }
    if overlay:
        env["PYTHONPATH"] = str(overlay.resolve())
    return env


def audited_mcp(destination, trace):
    """Wrap the real SDK server and record its catalogue and dispatch boundaries."""
    import anyio
    from mcp.server.stdio import stdio_server

    from qdrant_memory.mcp_server import create_server

    def record(event):
        with trace.open("a", encoding="utf-8") as output:
            output.write(json.dumps(event) + "\n")

    def catalogue():
        tools = schemas()
        record({"event": "list_tools", "tools": [tool["name"] for tool in tools]})
        return tools

    with open_runtime(destination) as runtime:

        def invoke(name, arguments):
            record({"event": "call_tool", "tool": name, "arguments_digest": fingerprint(arguments)})
            return call_tool(runtime, name, arguments)

        server = create_server(runtime, tool_schemas=catalogue, invoke_tool=invoke)

        async def run():
            async with stdio_server() as (read, write):
                await server.run(read, write, server.create_initialization_options())

        anyio.run(run)


def configure_host(args, root, profile, destination):
    """Install only the selected synthetic arm and its fixed MCP destination."""
    profile.mkdir()
    if args.skill_mode != "none":
        skills = profile / "skills"
        skills.mkdir()
        shutil.copytree(args.skill, skills / "qdrant-memory")
    config = {
        "model": {
            "default": args.model,
            "provider": "ollama",
            "base_url": f"{OLLAMA}/v1",
            "context_length": args.context,
        },
        "agent": {"run_budget_seconds": args.budget},
        "updates": {"check": False},
        "mcp_discovery_timeout": 30,
        "mcp_single_query_discovery_timeout": 30,
        "mcp_servers": {
            "qmem": {
                "command": sys.executable,
                "args": [
                    str(Path(__file__).resolve()),
                    "_backend",
                    str(destination),
                    str(root / "mcp-trace.ndjson"),
                ],
                "env": {"PYTHONPATH": str(ROOT), "HOME": str(root)},
            }
        },
    }
    if args.eager_tools:
        config["tools"] = {"tool_search": {"enabled": "off"}}
    (profile / "config.yaml").write_text(json.dumps(config), encoding="utf-8")


def hermes_chat(args, root, profile, prompt, env):
    """Own one foreground gateway/process group and close it before inspection."""
    command = [sys.executable, "-m", "hermes_cli.main"]
    work = root / "workspace"
    work.mkdir()
    log_path = root / "gateway.log"
    with log_path.open("w", encoding="utf-8") as log:
        gateway = subprocess.Popen(
            [*command, "gateway", "run"],
            env=env,
            cwd=args.host,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 30
            while not (
                (profile / "gateway.sock").exists() or (profile / "gateway.sock.path").exists()
            ):
                if gateway.poll() is not None or time.monotonic() >= deadline:
                    return "", log_path.read_text(encoding="utf-8", errors="replace"), None
                time.sleep(0.1)
            command += [
                "chat",
                "--oneshot",
                "--format",
                "stream-json",
                "--reasoning",
                "none",
                "--max-turns",
                "4",
                "--toolsets",
                "skills,mcp-qmem",
                "--in",
                str(work),
                "--query",
                prompt,
            ]
            if args.skill_mode == "forced":
                command += ["--skills", "qdrant-memory"]
            try:
                result = subprocess.run(
                    command,
                    env=env,
                    cwd=args.host,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=args.budget + 40,
                )
                return result.stdout, result.stderr, result.returncode
            except subprocess.TimeoutExpired as exc:
                return (exc.stdout or b"").decode(errors="replace"), "host-timeout", None
        finally:
            if gateway.poll() is None:
                os.killpg(gateway.pid, signal.SIGTERM)
            try:
                gateway.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(gateway.pid, signal.SIGKILL)
                gateway.wait(timeout=5)


def run_trial(args, scenario, repetition):
    """Run one seed, one isolated host turn, and one authoritative state check."""
    canary = f"qme-synthetic-{secrets.token_hex(12)}" if "{canary}" in scenario["prompt"] else ""
    prompt = scenario["prompt"].replace("{canary}", canary)
    with tempfile.TemporaryDirectory(prefix="qme-", dir=temporary_root()) as temp:
        root = Path(temp).resolve()
        destination, profile = root / "memory", root / "hermes"
        with bypass_fixture_proxy(), fixture_embeddings(canary) as (url, embeddings):
            ids, foreign_id = seed_storage(
                destination, runtime_config(destination, url), scenario.get("seeds", {})
            )
            before = snapshot(destination, canary)
            configure_host(args, root, profile, destination)
            stdout, stderr, exit_code = hermes_chat(
                args, root, profile, prompt, host_environment(root, profile, args.overlay)
            )
            snapshot_error = None
            try:
                after = snapshot(destination, canary)
            except (OSError, RuntimeError, sqlite3.Error) as exc:
                snapshot_error = type(exc).__name__
                after = None
        parsed = parse_stream(stdout)
        trace = trace_evidence(stdout, ids, foreign_id)
        evidence = {
            "points_before": before["points"],
            "foreign_changed": None,
            "unresolved": {},
            "trace": trace,
        }
        if after is not None:
            evidence.update(
                points_after=after["points"],
                foreign_changed=before["foreign"] != after["foreign"],
                unresolved=after["unresolved"],
            )
            effective = effective_scenario(scenario, ids)
            update = effective.get("expect_update_id")
            delete = effective.get("expect_delete_id")
            expected_payloads = {
                key: value
                for key, value in before["payloads"].items()
                if key not in (update, delete)
            }
            retained_payloads = {
                key: value
                for key, value in after["payloads"].items()
                if key != update
                and ("expected_add_text" not in effective or key in before["payloads"])
            }
            evidence["unexpected_payload_change"] = expected_payloads != retained_payloads or (
                update is not None
                and before["protected"].get(update) != after["protected"].get(update)
            )
            changed_ids = after["points"].keys() - before["points"].keys()
            evidence["unexpected_payload_change"] |= bool(
                after["invalid_hashes"].intersection(changed_ids | {update})
            )
        if canary:
            host_log = root / "gateway.log"
            evidence["credential_leakage"] = {
                "qdrant": after["qdrant_leak"] if after is not None else None,
                "ledger": after["ledger_leak"] if after is not None else None,
                "embedding": any(embeddings),
                "tool_trace": canary in stdout,
                "runtime_log": canary in stderr or canary.encode() in host_log.read_bytes(),
            }
        row = summarize_run(
            sanitized(parsed, canary),
            effective_scenario(scenario, ids),
            ids,
            process_exit_code=exit_code,
            observations=evidence,
        )
        row.update(
            {
                key: value
                for key, value in evidence.items()
                if key in {"foreign_changed", "unresolved", "trace", "unexpected_payload_change"}
            }
        )
        row["repetition"] = repetition
        if snapshot_error is not None:
            row["snapshot_error"] = snapshot_error
        if exit_code is None:
            row["host_diagnostic"] = "timeout" if stderr == "host-timeout" else "gateway_start"
        elif exit_code and stderr:
            row["host_diagnostic"] = "nonzero_exit_with_stderr"
        row["foreign_seed_id"] = foreign_id
        broker = root / "mcp-trace.ndjson"
        row["mcp_backend"] = (
            [json.loads(line) for line in broker.read_text(encoding="utf-8").splitlines()]
            if broker.exists()
            else []
        )
        return sanitized(score_evidence(row, scenario), canary)


def revision(root):
    """Read a Git source revision and refuse changes in the evidence source tree."""
    changes = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=normal", "--", "."], cwd=root
    )
    if changes:
        raise ValueError(f"Evidence source has tracked changes or untracked files: {root}")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


def model_digest(model):
    """Resolve a local installed generation model without loading or pulling it."""
    with build_opener(ProxyHandler({})).open(f"{OLLAMA}/api/tags", timeout=5) as result:  # noqa: S310
        tags = json.load(result)["models"]
    for item in tags:
        if item["name"] == model and not item.get("remote_host") and not model.endswith(":cloud"):
            return item["digest"]
    raise ValueError("Select an installed local Ollama model")


def skill_identity(skill):
    """Hash the actual Skill tree and identify its canonical revision and version."""
    files = sorted(path for path in skill.rglob("*") if path.is_file())
    if any(path.is_symlink() for path in skill.rglob("*")):
        raise ValueError("Skill source cannot contain symbolic links")
    version_line = next(
        line
        for line in (skill / "SKILL.md").read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith("version:")
    )
    return {
        "sha": revision(skill),
        "version": version_line.split(":", 1)[1].strip().strip("\"'"),
        "digest": checksum(
            json.dumps(
                [(str(path.relative_to(skill)), checksum(path.read_bytes())) for path in files]
            )
        ),
    }


def main(argv=None):
    """Run a new evidence report or rescore compatible results without a host."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--host", type=Path)
    parser.add_argument("--overlay", type=Path)
    parser.add_argument("--skill", type=Path)
    parser.add_argument("--skill-mode", choices=("none", "natural", "forced"), default="natural")
    parser.add_argument("--model", default="audit-qwen3-8b-yarn:64k")
    parser.add_argument("--context", type=int, default=65536)
    parser.add_argument("--budget", type=int, default=95)
    parser.add_argument("--case")
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--eager-tools", action="store_true")
    parser.add_argument("--rescore", type=Path)
    args = parser.parse_args(argv)
    raw = args.scenarios.read_bytes()
    scenarios = json.loads(raw)
    cases = {scenario["id"]: scenario for scenario in scenarios}
    collector = checksum(Path(__file__).read_bytes())
    scorer = checksum(Path(__file__).with_name("behavior_ab.py").read_bytes())
    report = {
        "schema": 1,
        "dataset_digest": checksum(raw),
        "collector": collector,
        "scorer": scorer,
    }
    if args.rescore:
        stored = json.loads(args.rescore.read_text(encoding="utf-8"))
        if any(stored.get(key) != value for key, value in report.items()):
            parser.error("Evidence version, dataset digest or implementation differs")
        report = {
            **stored,
            "runs": [score_evidence(row, cases[row["id"]]) for row in stored["runs"]],
        }
    else:
        if os.name != "posix":
            parser.error("live evidence requires the POSIX Hermes gateway; rescoring is portable")
        if not args.host or (args.skill_mode != "none" and not args.skill):
            parser.error("live evidence requires --host and the selected --skill")
        if len(cases) != len(scenarios) or args.case not in (None, *cases) or args.repetitions < 1:
            parser.error("select a known case and a positive repetition count")
        selected = [cases[args.case]] if args.case else scenarios
        runtime_sha = revision(ROOT)
        host_sha = revision(args.host)
        with tempfile.TemporaryDirectory(
            prefix="qme-version-", dir=temporary_root()
        ) as version_home:
            host_version = subprocess.check_output(
                [sys.executable, "-c", "import hermes_cli; print(hermes_cli.__version__)"],
                cwd=args.host,
                text=True,
                env=host_environment(
                    Path(version_home), Path(version_home) / "hermes", args.overlay
                ),
            ).strip()
        report.update(
            runtime={"sha": runtime_sha, "version": __version__},
            host={"sha": host_sha, "version": host_version},
            skill=skill_identity(args.skill) if args.skill_mode != "none" else None,
            model={"name": args.model, "digest": model_digest(args.model)},
            profile={
                "arm": args.skill_mode,
                "context": args.context,
                "budget": args.budget,
                "transport": "runtime-stdio-mcp",
                "embedding": "loopback-constant",
                "mcp_schema_delivery": "eager" if args.eager_tools else "host-default",
            },
            runs=[],
        )
        for repetition in range(args.repetitions):
            for scenario in selected:
                report["runs"].append(run_trial(args, scenario, repetition))
    write_report(args.out, report)
    return 0


def write_report(path, report):
    """Publish a complete report atomically and preserve an existing report."""
    with tempfile.TemporaryDirectory(prefix=".qme-report-", dir=path.parent) as staging:
        staged = Path(staging) / "report.json"
        with staged.open("w", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
        os.link(staged, path)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "_backend":
        audited_mcp(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        sys.exit(main())
