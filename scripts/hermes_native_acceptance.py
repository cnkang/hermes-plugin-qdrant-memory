"""Test native Hermes CLI installs, updates and provider restart with synthetic data."""

import errno
import hashlib
import json
import os
import re
import shutil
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
MINIMUM = "f97608f178d1ffeca59860195ab7da295f7c8e5f"  # Hermes 0.21.5
MARKER = "Synthetic Cedar restore marker"
DELETED = "Synthetic Juniper removed marker"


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


def run(args, env, *, check=True, timeout=90):
    """Never send credentials, raw scanner output or profile data to CI logs."""
    result = subprocess.run(
        args, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
    )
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
        if "Decision: BLOCKED" in result.stdout + result.stderr:
            return "BLOCKED: Hermes did not approve this source in non-interactive mode"
        return f"FAIL: Hermes CLI exited {result.returncode}"
    return None


def verify_restart(bootstrap, env, home, revision, kind, *, seed):
    """Use two independent real host processes, with explicit write and native prefetch."""
    python = str(bootstrap / "python")
    # On managed hosts use the interpreter selected by Hermes, not the PM service venv.
    select = (
        "from pm.paths import repo_root; from pm.environments import project_python; "
        "print(project_python(repo_root()))"
    )
    chosen = run([python, "-I", "-c", select], env, check=False)
    if chosen.returncode == 0:
        python = chosen.stdout.strip()
    elif kind == "latest-main":
        raise RuntimeError("Hermes did not select its managed dependency environment")
    executable = [python, "-I", str(Path(__file__).resolve()), "--probe"]
    if seed:
        run([*executable, revision, "write"], env)
    run([*executable, revision, "recall"], env)
    if not (home / "qdrant-memory" / "state.db").is_file():
        raise RuntimeError("missing profile Ledger")


def probe(revision, mode):
    """Load the configured provider exactly as Hermes does and check persisted state."""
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

    def call(tool, **arguments):
        """Invoke a real registered provider tool without an LLM or external service."""
        result = provider.handle_tool_call("qdrant_memory_" + tool, arguments, session_id=session)
        parsed = json.loads(result) if isinstance(result, str) else result
        assert "error" not in parsed
        return parsed

    try:
        assert provider.wait_idle(25)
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


def accept(work, source, host, requested, kind, port):
    """Exercise fresh install and normal update independently, never override trust."""
    outcomes = {}
    seed_env = fixture_env(work / "bootstrap", port)
    sha = git(source, seed_env, "rev-parse", "HEAD")
    host_sha = git(host, seed_env, "rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40}", requested) or requested != sha:
        raise RuntimeError("Runtime checkout is not the expected immutable SHA")
    if kind == "minimum" and host_sha != MINIMUM:
        raise RuntimeError("minimum Hermes checkout is not the pinned SHA")
    print(f"Runtime SHA {sha}; Hermes {kind} SHA {host_sha}; upgrade starts at {PUBLISHED}")
    git(source, seed_env, "merge-base", "--is-ancestor", PUBLISHED, sha)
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
    install = [hermes, "plugins", "install", url, "--enable"]
    if kind == "latest-main":
        install.append("--yes-deps")  # Dependency consent only, not scan approval.
    for case, initial in (("upgrade", PUBLISHED), ("fresh", sha)):
        env = fixture_env(work / case, port)
        home = Path(env["HERMES_HOME"])
        revision = [] if case == "upgrade" else ["--ref", sha]
        stage = "initial install"
        try:
            status = require_install(run([*install, *revision], env, check=False, timeout=240))
            if status is not None:
                outcomes[case] = status
                continue
            stage = "native registration and initial restart"
            run([hermes, "config", "set", "memory.provider", PLUGIN], env)
            run([hermes, "plugins", "doctor", PLUGIN, "--ci"], env)
            run([hermes, "memory", "status"], env)
            verify_restart(bootstrap, env, home, initial, kind, seed=True)
            if case == "upgrade":
                stage = "native update"
                git(mirror, seed_env, "update-ref", "refs/heads/acceptance", sha, PUBLISHED)
                result = run([hermes, "plugins", "update", PLUGIN], env, check=False, timeout=240)
                status = require_install(result)
                if status is not None:
                    outcomes[case] = status
                    continue
                stage = "post-upgrade registration and restart"
                run([hermes, "plugins", "doctor", PLUGIN, "--ci"], env)
                run([hermes, "memory", "status"], env)
                # A third host process checks old data under the newly selected plugin.
                verify_restart(bootstrap, env, home, sha, kind, seed=False)
            outcomes[case] = "PASS"
        except (RuntimeError, subprocess.TimeoutExpired):
            outcomes[case] = f"FAIL: {stage}"
        finally:
            if case == "upgrade" and git(mirror, seed_env, "rev-parse", "HEAD") == PUBLISHED:
                git(mirror, seed_env, "update-ref", "refs/heads/acceptance", sha, PUBLISHED)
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
    host, revision, kind = sys.argv[1:]
    if kind not in ("minimum", "latest-main"):
        raise RuntimeError("unknown Hermes host")
    source = Path(__file__).resolve().parents[1]
    path = tempfile.mkdtemp(prefix="hermes-native-", dir=os.environ.get("RUNNER_TEMP"))
    try:
        with ThreadingHTTPServer(("127.0.0.1", 0), Embeddings) as service:
            thread = threading.Thread(target=service.serve_forever, daemon=True)
            thread.start()
            try:
                results = accept(
                    Path(path), source, Path(host).resolve(), revision, kind, service.server_port
                )
            finally:
                service.shutdown()
                thread.join()
        for case, result in results.items():
            print(f"{case}: {result}", flush=True)
    finally:
        cleanup(path)
    if any(result != "PASS" for result in results.values()):
        raise SystemExit("Native install and upgrade qualification did not pass.")


if __name__ == "__main__":
    main()
