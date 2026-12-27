"""Test native Hermes CLI installs, updates and provider restart with synthetic data."""

import argparse
import errno
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLUGIN = "qdrant-memory"
PUBLISHED = "62cf418f3de3ab59dd93989eb5f5c40131317605"  # Runtime 0.7.3
PREVIOUS = "144f3b716aa953c6a7c5e3bf0d5a1e47960bba56"  # Runtime 0.8.0
MINIMUM = "1432f26bd6df5474ce36fb3c77acf4555de283c7"  # Hermes 1.0.1
MARKER = "Synthetic Cedar restore marker"
DELETED = "Synthetic Juniper removed marker"
AFTER_UPGRADE = "Synthetic Maple post-upgrade marker"
TOOLS = {
    "qdrant_memory_search",
    "qdrant_memory_add",
    "qdrant_memory_update",
    "qdrant_memory_delete",
}
HOSTS = ("minimum", "latest-stable", "latest-main", "canary")


def versions_module():
    """Load the adjacent resolver even when Python runs in isolated mode."""
    path = Path(__file__).resolve().with_name("hermes_native_versions.py")
    spec = importlib.util.spec_from_file_location("hermes_native_versions", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Embeddings(BaseHTTPRequestHandler):
    """Answer only the loopback fixture's Ollama embedding request."""

    def do_POST(self):
        """Return an eight-dimensional deterministic, nonzero embedding."""
        size = int(self.headers.get("Content-Length", "0"))
        if self.path != "/api/embed" or not 0 < size <= 65536:
            self.send_error(400)
            return
        texts = json.loads(self.rfile.read(size))["input"]
        if isinstance(texts, str):
            texts = [texts]
        vectors = [
            [(byte + 1) / 256 for byte in hashlib.sha256(text.encode()).digest()[:8]]
            for text in texts
        ]
        payload = json.dumps({"embeddings": vectors}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        """Do not copy input or fixture requests to the CI log."""


def terminate_tree(process):
    """Stop a timed-out command and the Linux descendants it started."""
    targets = [process.pid]
    if sys.platform.startswith("linux"):
        children = {}
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                stat = (entry / "stat").read_text(encoding="utf-8")
                parent = int(stat.rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            children.setdefault(parent, []).append(int(entry.name))
        for parent in targets:
            targets.extend(children.get(parent, []))
    for pid in reversed(targets):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run(args, env, *, check=True, timeout=90):
    """Never send credentials, raw scanner output or profile data to CI logs."""
    with subprocess.Popen(
        args,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            terminate_tree(process)
            process.communicate()
            raise
        result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
    if check and result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed (exit {result.returncode})")
    return result


def git(repo, env, *args):
    """Run Git only against the explicitly chosen test checkout or mirror."""
    return run(["git", "-C", str(repo), *args], env).stdout.strip()


def fixture_env(work, port):
    """Create a fresh profile without inheriting user configuration or credentials."""
    for name in ("home", "profile", "runtime", "tmp"):
        (work / name).mkdir(parents=True)
    home = work / "profile"
    config = {
        "schema_version": 1,
        "scope": {"user_id": "acceptance-user", "agent_id": "hermes"},
        "qdrant": {"mode": "embedded", "collection": "hermes_native_acceptance"},
        "embedding": {
            "mode": "plugin",
            "provider": "ollama",
            "model": "synthetic-fixture",
            "base_url": f"http://127.0.0.1:{port}",
            "dimensions": 8,
        },
    }
    (home / "qdrant-memory.json").write_text(json.dumps(config), encoding="utf-8")
    # A new HOME also keeps Git and Hermes's PM state separate from the machine.
    return {
        "PATH": os.environ["PATH"],
        "LANG": "C.UTF-8",
        "HOME": str(work / "home"),
        "TMPDIR": str(work / "tmp"),
        "HERMES_HOME": str(home),
        "HERMES_RUNTIME_DIR": str(work / "runtime"),
        "UV_NO_CONFIG": "1",
        "UV_NO_PROGRESS": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "NO_COLOR": "1",
    }


def require_install(result):
    """Classify an interactive trust refusal without granting an override."""
    if result.returncode:
        receipt = result.stdout + result.stderr
        if "Decision: BLOCKED" in receipt or "Security scan blocked plugin install" in receipt:
            return "BLOCKED: Hermes did not approve this source in non-interactive mode"
        return f"FAIL: Hermes CLI exited {result.returncode}"
    return None


def verify_restart(bootstrap, env, home, revision, *, seed):
    """Use two independent real host processes, with explicit write and native prefetch."""
    python = str(bootstrap / "python")
    # On managed hosts use the interpreter selected by Hermes, not the PM service venv.
    select = (
        "from pm.paths import repo_root; from pm.environments import project_python; "
        "print(project_python(repo_root()))"
    )
    python = run([python, "-I", "-c", select], env).stdout.strip()
    executable = [python, "-I", str(Path(__file__).resolve()), "--probe"]
    if seed:
        run([*executable, revision, "write"], env)
    run([*executable, revision, "recall"], env)
    if not (home / "qdrant-memory" / "state.db").is_file():
        raise RuntimeError("missing profile Ledger")


def verify_post_upgrade_write(bootstrap, env, revision):
    """Write through the upgraded host tools and recall the record after another restart."""
    select = (
        "from pm.paths import repo_root; from pm.environments import project_python; "
        "print(project_python(repo_root()))"
    )
    python = run([str(bootstrap / "python"), "-I", "-c", select], env).stdout.strip()
    executable = [python, "-I", str(Path(__file__).resolve()), "--probe"]
    run([*executable, revision, "post-write"], env)
    run([*executable, revision, "post-recall"], env)


def upgrade_paths(source, env, candidate, catalog):
    """Build independent upgrades from the live Catalog and retained older releases."""
    catalog_sha = catalog["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", catalog_sha):
        raise RuntimeError("invalid Catalog revision")
    manifest = git(source, env, "show", f"{catalog_sha}:plugin.yaml")
    versions = re.findall(r"""(?m)^version:\s*["']?([^"'\s]+)["']?\s*$""", manifest)
    if versions != [catalog["version"]]:
        raise RuntimeError("Catalog version does not match its Runtime commit")
    paths = {"upgrade-catalog": catalog_sha}
    for case, initial in (("upgrade-0.8.0", PREVIOUS), ("upgrade", PUBLISHED)):
        # The Catalog case already exercises an identical starting revision.
        if initial not in paths.values():
            paths[case] = initial
    for initial in paths.values():
        git(source, env, "merge-base", "--is-ancestor", initial, candidate)
    return paths


def probe(revision, mode):
    """Load the configured provider exactly as Hermes does and check persisted state."""
    from agent.memory_manager import MemoryManager
    from hermes_cli.config import load_config
    from plugins.memory import load_memory_provider

    home = Path(os.environ["HERMES_HOME"])
    assert load_config()["memory"]["provider"] == PLUGIN
    assert git(home / "plugins" / PLUGIN, os.environ, "rev-parse", "HEAD") == revision
    provider = load_memory_provider(PLUGIN)
    assert provider is not None
    session = f"hermes-acceptance-{revision[:12]}-{mode}"
    provider.initialize(session, hermes_home=str(home), user_id="acceptance-user")
    ledger = home / "qdrant-memory" / "state.db"
    checkpoint = home / "acceptance-checkpoint.json"
    later = home / "acceptance-after-upgrade.json"

    def call(tool, **arguments):
        """Invoke a real registered provider tool without an LLM or external service."""
        result = provider.handle_tool_call("qdrant_memory_" + tool, arguments, session_id=session)
        parsed = json.loads(result) if isinstance(result, str) else result
        assert "error" not in parsed
        return parsed

    try:
        assert provider.wait_idle(25)
        manager = MemoryManager()
        manager.add_provider(provider)
        registered = [
            schema.get("name") or schema.get("function", {}).get("name")
            for schema in manager.get_all_tool_schemas()
        ]
        assert TOOLS.issubset(set(registered))
        assert all(registered.count(tool) == 1 and manager.has_tool(tool) for tool in TOOLS)
        routed = manager.handle_tool_call("qdrant_memory_search", {"query": MARKER})
        routed = json.loads(routed) if isinstance(routed, str) else routed
        assert "error" not in routed

        if mode in ("post-write", "post-recall"):
            if mode == "post-write":
                result = manager.handle_tool_call("qdrant_memory_add", {"text": AFTER_UPGRADE})
                result = json.loads(result) if isinstance(result, str) else result
                assert "error" not in result
                later.write_text(json.dumps({"id": result["id"]}), encoding="utf-8")
            expected = json.loads(later.read_text(encoding="utf-8"))["id"]
            found = call("search", query=AFTER_UPGRADE)["memories"]
            assert (expected, AFTER_UPGRADE) in [(record["id"], record["text"]) for record in found]
            original = json.loads(checkpoint.read_text(encoding="utf-8"))
            retained = call("search", query=MARKER)["memories"]
            assert (original["kept"], MARKER) in [
                (record["id"], record["text"]) for record in retained
            ]
            assert all(record["text"] != DELETED for record in retained + found)
            assert (
                hashlib.sha256((home / "qdrant-memory.json").read_bytes()).hexdigest()
                == original["profile"]
            )
            return
        if mode == "write":
            kept = call("add", text=MARKER)["id"]
            removed = call("add", text=DELETED)["id"]
            call("delete", id=removed)
        else:
            before = json.loads(checkpoint.read_text(encoding="utf-8"))
            kept = before["kept"]
            provider.queue_prefetch(MARKER, session_id=session)
            assert provider.wait_idle(25)
            context = provider.prefetch(MARKER, session_id=session)
            assert MARKER in context and DELETED not in context
        corpus = call("search", query=MARKER)["memories"]
        assert [(record["id"], record["text"]) for record in corpus] == [(kept, MARKER)]
    finally:
        provider.shutdown()
    with sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True) as database:
        assert database.execute("PRAGMA quick_check").fetchone() == ("ok",)
        records = database.execute(
            "SELECT idempotency_key, status FROM operations ORDER BY idempotency_key"
        ).fetchall()
    assert sum(status == "COMMITTED" for _, status in records) >= 3
    state = {
        "kept": kept,
        "profile": hashlib.sha256((home / "qdrant-memory.json").read_bytes()).hexdigest(),
        "ledger": hashlib.sha256(json.dumps(records).encode()).hexdigest(),
    }
    if mode == "write":
        checkpoint.write_text(json.dumps(state), encoding="utf-8")
    else:
        assert state == before


def accept(work, source, host, requested, kind, port, *, inputs=None, report=None):
    """Exercise fresh install and normal update independently, never override trust."""
    outcomes = {}
    seed_env = fixture_env(work / "bootstrap", port)
    sha = git(source, seed_env, "rev-parse", "HEAD")
    host_sha = git(host, seed_env, "rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40}", requested) or requested != sha:
        raise RuntimeError("Runtime checkout is not the expected immutable SHA")
    if kind == "minimum" and host_sha != MINIMUM:
        raise RuntimeError("minimum Hermes checkout is not the pinned SHA")
    if inputs is None:
        catalog = versions_module().catalog_entry(versions_module().Metadata().catalog())
    else:
        selected = inputs["hosts"][kind]
        if host_sha != selected["sha"]:
            raise RuntimeError("Hermes checkout is not the resolved immutable SHA")
        catalog = inputs["catalog"]
    paths = upgrade_paths(source, seed_env, sha, catalog)
    print(f"Runtime SHA {sha}; Hermes {kind} SHA {host_sha}")
    for case, initial in paths.items():
        print(f"{case}: upgrade starts at {initial}")
    if report is not None:
        report.update(
            {
                "runtime_sha": sha,
                "host": kind,
                "hermes_sha": host_sha,
                "hermes_version": (
                    inputs["hosts"][kind]["version"]
                    if inputs is not None
                    else ("v1.0.1" if kind == "minimum" else kind)
                ),
                "catalog": catalog,
                "upgrade_paths": paths,
                "outcomes": outcomes,
            }
        )
    mirror = work / "source.git"
    run(["git", "clone", "--bare", "--no-hardlinks", str(source), str(mirror)], seed_env)
    git(mirror, seed_env, "symbolic-ref", "HEAD", "refs/heads/acceptance")
    git(mirror, seed_env, "update-ref", "refs/heads/acceptance", PUBLISHED)
    url = mirror.as_uri()
    bootstrap = work / "venv" / "bin"
    run(
        [
            "uv",
            "sync",
            "--project",
            str(host),
            "--frozen",
            "--no-dev",
            "--no-default-groups",
            "--extra",
            "mcp",
            "--python",
            sys.executable,
        ],
        {**seed_env, "UV_PROJECT_ENVIRONMENT": str(bootstrap.parent)},
        timeout=360,
    )
    hermes = str(bootstrap / "hermes")
    # Both supported hosts accept dependency consent separately from scanner approval.
    install = [hermes, "plugins", "install", url, "--enable", "--yes-deps"]
    for case, initial in (*paths.items(), ("fresh", sha)):
        env = fixture_env(work / case, port)
        home = Path(env["HERMES_HOME"])
        upgrade = case != "fresh"
        revision = [] if upgrade else ["--ref", sha]
        stage = "initial install"
        try:
            if upgrade:
                git(mirror, seed_env, "update-ref", "refs/heads/acceptance", initial)
            status = require_install(run([*install, *revision], env, check=False, timeout=240))
            if status is not None:
                outcomes[case] = status
                continue
            stage = "native registration and initial restart"
            run([hermes, "config", "set", "memory.provider", PLUGIN], env)
            run([hermes, "plugins", "doctor", PLUGIN, "--ci"], env)
            run([hermes, "memory", "status"], env)
            verify_restart(bootstrap, env, home, initial, seed=True)
            if upgrade:
                stage = "native update"
                git(mirror, seed_env, "update-ref", "refs/heads/acceptance", sha, initial)
                result = run([hermes, "plugins", "update", PLUGIN], env, check=False, timeout=240)
                status = require_install(result)
                if status is not None:
                    outcomes[case] = status
                    continue
                stage = "post-upgrade registration and restart"
                run([hermes, "plugins", "doctor", PLUGIN, "--ci"], env)
                run([hermes, "memory", "status"], env)
                # A third host process checks old data under the newly selected plugin.
                verify_restart(bootstrap, env, home, sha, seed=False)
                stage = "post-upgrade write and restart"
                verify_post_upgrade_write(bootstrap, env, sha)
            outcomes[case] = "PASS"
        except (RuntimeError, subprocess.TimeoutExpired):
            outcomes[case] = f"FAIL: {stage}"
        finally:
            if upgrade:
                git(mirror, seed_env, "update-ref", "refs/heads/acceptance", sha)
    return outcomes


def cleanup(path):
    """Retry bounded cleanup of this temporary tree if Hermes is finishing a write."""
    for delay in (0.1, 0.5, 1, None):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY or delay is None:
                raise
            time.sleep(delay)


def main():
    """Run only in a disposable runner and show per-path qualification results."""
    if sys.argv[1] == "--probe":
        probe(*sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("revision")
    parser.add_argument("kind", choices=HOSTS)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    inputs = json.loads(args.inputs.read_text(encoding="utf-8")) if args.inputs else None
    source = Path(__file__).resolve().parents[1]
    path = tempfile.mkdtemp(prefix="hermes-native-", dir=os.environ.get("RUNNER_TEMP"))
    report = {
        "host": args.kind,
        "runtime_sha": args.revision,
        "python": sys.version.split()[0],
        "status": "FAIL",
        "outcomes": {},
    }
    try:
        with ThreadingHTTPServer(("127.0.0.1", 0), Embeddings) as service:
            thread = threading.Thread(target=service.serve_forever, daemon=True)
            thread.start()
            try:
                results = accept(
                    Path(path),
                    source,
                    Path(args.host).resolve(),
                    args.revision,
                    args.kind,
                    service.server_port,
                    inputs=inputs,
                    report=report,
                )
            finally:
                service.shutdown()
                thread.join()
        for case, result in results.items():
            print(f"{case}: {result}", flush=True)
        if results and all(result == "PASS" for result in results.values()):
            report["status"] = "PASS"
    finally:
        if args.report:
            args.report.write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        cleanup(path)
    if report["status"] != "PASS":
        raise SystemExit("Native install and upgrade qualification did not pass.")


if __name__ == "__main__":
    main()
