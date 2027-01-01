"""Drive real Hermes conversations and observe memory lifecycle stages."""

import functools
import hashlib
import importlib
import inspect
import json
import os
import secrets
import socket
import sqlite3
import sys
import threading
import time
import traceback
from pathlib import Path

from ..natural_eval_stage_faults import FaultSpec, StageFaultController
from .models import ModelService
from .scoring import matches

SYSTEM = (
    "NATURAL-EVAL-CONVERSATION. You are a helpful assistant. "
    "When the user asks a question, answer using only information available in the current "
    "conversation and recalled memory. If that information does not answer the question, "
    "reply exactly: I don't know. When the user states information, acknowledge it briefly."
)


def atomic_json(path, value):
    """Durably replace a JSON file using an atomic rename."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def read_json(path):
    """Read a UTF-8 JSON document."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ephemeral_owner_token(work):
    """Create or reuse a per-case random owner token inside the disposable work dir."""
    token_path = Path(work) / "owner-token"
    try:
        fd = os.open(token_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return token_path.read_text(encoding="utf-8").strip()
    token = secrets.token_urlsafe(32)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(token)
    return token


def process_usage():
    """Return process CPU seconds and peak RSS, or zeros when the host cannot report them."""
    try:
        import resource
    except ImportError:
        return 0.0, 0
    usage = resource.getrusage(resource.RUSAGE_SELF)
    peak = usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024
    return usage.ru_utime + usage.ru_stime, int(peak)


def preload(host):
    """Import host and storage libraries before any scenario-specific state exists."""
    sys.path.insert(0, str(host))
    importlib.import_module("run_agent")
    for name in (
        "openai",
        "openai.resources",
        "openai.resources.chat",
        "openai.lib.streaming",
        "qdrant_client",
        "qdrant_client.local",
        "agent.conversation_loop",
        "agent.turn_context",
        "agent.auxiliary_client",
        "tools.schemas",
        "hermes_cli.plugins",
        "plugins.memory",
        "agent.memory_manager",
        "agent.conversation_compression",
    ):
        try:
            importlib.import_module(name)
        except ImportError:
            continue
    try:
        from tools.schemas import get_tool_definitions

        get_tool_definitions(enabled_toolsets=[])
    except Exception:
        pass


def install_network_guard(config):
    """Block fixture traffic and unapproved destinations outside configured services."""
    from urllib.parse import urlsplit

    allowed = {"127.0.0.1", "::1", "localhost"}
    urls = []
    if config["model_mode"] == "real":
        urls.extend([config.get("chat_url"), config.get("extraction_url")])
    if config["embedding"] != "fixture":
        urls.append(config.get("embedding_url"))
    if config.get("qdrant_url"):
        urls.append(config["qdrant_url"])
    for url in urls:
        if url:
            host = urlsplit(url).hostname
            if host:
                allowed.add(host)
                try:
                    for item in socket.getaddrinfo(host, None):
                        allowed.add(item[4][0])
                except OSError:
                    pass

    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def check(sock, address):
        """Reject connections to destinations outside the frozen configuration."""
        if sock.family == socket.AF_UNIX:
            return
        host = address[0] if isinstance(address, tuple) else address
        if host not in allowed:
            raise PermissionError(f"Evaluation blocked network destination: {host}")

    def connect(sock, address):
        """Connect only to an allowed destination."""
        check(sock, address)
        return original_connect(sock, address)

    def connect_ex(sock, address):
        """Connect with error codes only to an allowed destination."""
        check(sock, address)
        return original_connect_ex(sock, address)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex


def profile_home(work, profile):
    """Return the disposable home directory for a named profile."""
    return Path(work) / "profiles" / profile


def prepare_profiles(work, case, lane, config):
    """Create isolated profile configuration for one scenario."""
    work = Path(work)
    for name in ("home", "runtime", "tmp"):
        (work / name).mkdir(parents=True, exist_ok=True)
    profiles = {"main"}
    for step in case["steps"]:
        if step.get("profile"):
            profiles.add(step["profile"])
    for profile in sorted(profiles):
        home = profile_home(work, profile)
        (home / "plugins").mkdir(parents=True, exist_ok=True)
        home.chmod(0o700)
        if lane["arm"] != "A":
            link = home / "plugins" / "qdrant-memory"
            if not link.exists():
                link.symlink_to(Path(lane["source"]).resolve(), target_is_directory=True)


class Driver:
    """Execute a contiguous portion of a scenario in one host process."""

    def __init__(self, job, service):
        """Bind the scenario, profile, and recording model service."""
        self.job = job
        self.case = job["case"]
        self.lane = job["lane"]
        self.config = job["config"]
        self.work = Path(job["work"])
        self.profile = job["profile"]
        self.home = profile_home(self.work, self.profile)
        self.service = service
        self.trace = job["trace"]
        self.agent = None
        self.provider = None
        self.history = []
        self.user = None
        self.session = None
        self.last_search = None
        self.last_sync = None
        self.lock = threading.RLock()
        self.patched = set()
        self.embedding_faults = None
        self.revoked = bool(self.trace.get("revoked"))

    def event(self, kind, **data):
        """Append a lifecycle observation to the scenario trace."""
        with self.lock:
            self.trace["events"].append(
                {
                    "kind": kind,
                    "pid": os.getpid(),
                    "profile": self.profile,
                    "session": self.session,
                    **data,
                }
            )

    def configure(self):
        """Write host and plugin settings for the current loopback service."""
        cfg = self.config
        memory = {"memory_enabled": False, "user_profile_enabled": False}
        if self.lane["arm"] != "A":
            memory["provider"] = "qdrant-memory"
        host = {
            "model": {
                "default": cfg["chat_model"],
                "provider": "custom",
                "base_url": self.service.url + "/v1",
                "context_length": cfg.get("context_length", 128000),
            },
            "memory": memory,
            "plugins": {"isolation": "in_process", "enabled": ["qdrant-memory"]},
        }
        if any(step["op"] == "compress" for step in self.case["steps"]):
            host["compression"] = {
                "protect_first_n": 0,
                "protect_last_n": 2,
                "tail_mode": "legacy",
            }
        (self.home / "config.yaml").write_text(json.dumps(host), encoding="utf-8")
        path = self.home / "qdrant-memory.json"
        if path.exists():
            plugin = read_json(path)
        else:
            qdrant = {"mode": cfg["storage"], "collection": "natural_conversation"}
            if cfg["storage"] != "embedded":
                digest = hashlib.sha256(
                    f"{self.job['run_id']}:{self.lane['id']}:{self.case['id']}:{self.profile}".encode()
                ).hexdigest()[:24]
                qdrant.update(
                    collection="natural_" + digest,
                    url=cfg["qdrant_url"],
                )
            plugin = {
                "schema_version": 1,
                "scope": {"user_id": "alice", "agent_id": "hermes"},
                "qdrant": qdrant,
                "embedding": {
                    "mode": "plugin",
                    "provider": "ollama",
                    "model": cfg["embedding_model"],
                    "base_url": self.service.url,
                    "dimensions": cfg["embedding_dimensions"],
                },
            }
            if cfg["extraction"] == "runtime-local":
                plugin["llm"] = {
                    "mode": "runtime-local",
                    "base_url": self.service.url + "/v1",
                    "model": cfg.get("extraction_model") or cfg["chat_model"],
                }
            if self.case.get("owner"):
                token = os.environ.get("QM_NATURAL_EVAL_TOKEN") or ephemeral_owner_token(self.work)
                policy = self.home / "owner-policy.json"
                grant = {
                    "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                    "principal": "native",
                    "owner_id": "alice",
                    "space_id": "hermes-private",
                    "permission": "write",
                    "visibility": "private",
                    "logical_agent_id": "hermes",
                    "device_id": "native",
                }
                policy.write_text(json.dumps({"clients": [grant]}), encoding="utf-8")
                policy.chmod(0o600)
                plugin["native_owner"] = {
                    "enabled": True,
                    "policy": str(policy),
                    "port": 0,
                    "private_token_env": "QM_NATURAL_EVAL_TOKEN",
                }
        plugin["embedding"]["base_url"] = self.service.url
        if plugin.get("llm", {}).get("mode") == "runtime-local":
            plugin["llm"]["base_url"] = self.service.url + "/v1"
        path.write_text(json.dumps(plugin), encoding="utf-8")
        path.chmod(0o600)

    def wrap(self, cls, name, factory):
        """Install one observational wrapper on a class method."""
        key = (cls, name)
        if key in self.patched or not hasattr(cls, name):
            return
        original = getattr(cls, name)
        replacement = factory(original)
        functools.update_wrapper(replacement, original)
        setattr(cls, name, replacement)
        self.patched.add(key)

    def wrap_embedding(self, original):
        """Inject a synthetic HTTP failure before crossing the model service thread boundary."""

        def wrapped(provider, texts):
            """Use the caller stack instead of the shared model service phase."""
            controller = self.embedding_faults
            if controller is not None:
                frames = (
                    (frame.f_globals.get("__name__", ""), frame.f_code.co_name)
                    for frame, _ in traceback.walk_stack(sys._getframe())
                )
                stage, fault = controller.check_embedding(frames, texts, turn=self.service.turn)
                self.event(
                    "embedding_stage",
                    stage=stage,
                    turn=self.service.turn,
                    fault_injected=fault is not None,
                )
                if fault is not None:
                    import httpx

                    request = httpx.Request("POST", "http://127.0.0.1/api/embed")
                    httpx.Response(fault.status, request=request).raise_for_status()
            return original(provider, texts)

        return wrapped

    def instrument(self, provider):
        """Observe extraction, admission, writes, retrieval, and recall without changing them."""
        if provider is None or getattr(provider, "name", None) != "qdrant-memory":
            return
        module = sys.modules[type(provider).__module__]
        package = module.__package__
        source = Path(module.__file__).resolve()
        expected = Path(self.lane["source"]).resolve()
        if not source.is_relative_to(expected):
            raise RuntimeError(f"Hermes loaded an unexpected Runtime source: {source}")
        self.trace["runtime_source"] = str(source)
        runtime_cls = importlib.import_module(package + ".runtime").Runtime
        extractor_cls = importlib.import_module(package + ".extraction").Extractor
        store_cls = importlib.import_module(package + ".qdrant_store").QdrantStore
        provider_cls = type(provider)
        driver = self

        def scope_data(scope):
            """Serialize a Runtime scope."""
            return {"user": scope.user_id, "agent": scope.agent_id, "profile": driver.profile}

        def extract_factory(original):
            """Wrap extraction to retain candidates before Runtime admission."""

            def wrapped(extractor, event):
                """Record candidates returned by the actual extractor."""
                result = original(extractor, event)
                scope = event.get("scope", {})
                with driver.lock:
                    for candidate in result if isinstance(result, list) else []:
                        if isinstance(candidate, dict) and isinstance(candidate.get("text"), str):
                            driver.trace["candidates"].append(
                                {
                                    "text": candidate["text"],
                                    "phase": driver.service.phase,
                                    "user": scope.get("user_id"),
                                    "profile": driver.profile,
                                    "event_kind": event.get("kind"),
                                }
                            )
                return result

            return wrapped

        def plan_factory(original):
            """Wrap candidate planning to record Runtime admission decisions."""

            def wrapped(runtime, event, scope, candidate, filters):
                """Record an admission decision and preserve its result."""
                result = original(runtime, event, scope, candidate, filters)
                with driver.lock:
                    row = {
                        "text": candidate.get("text", ""),
                        "phase": driver.service.phase,
                        **scope_data(scope),
                    }
                    if result:
                        driver.trace["admitted"].append({**row, "id": str(result[0])})
                    else:
                        driver.trace["rejected"].append(row)
                return result

            return wrapped

        def upsert_factory(original):
            """Wrap storage writes to record successful Qdrant persistence."""

            def wrapped(store, records):
                """Record persisted values after the underlying write succeeds."""
                records = list(records)
                result = original(store, records)
                with driver.lock:
                    for identifier, value in records:
                        driver.trace["writes"].append(
                            {
                                "id": str(identifier),
                                "text": value.get("text", ""),
                                "user": value.get("user_id"),
                                "profile": driver.profile,
                                "phase": driver.service.phase,
                            }
                        )
                return result

            return wrapped

        def search_factory(original):
            """Wrap retrieval to distinguish automatic and diagnostic searches."""

            def wrapped(store, query, scope, filters=None, top_k=None):
                """Record the ranked results of a scoped search."""
                result = original(store, query, scope, filters=filters, top_k=top_k)
                row = {
                    "query": query,
                    "phase": driver.service.phase,
                    "session": driver.session,
                    **scope_data(scope),
                    "results": [
                        {
                            "id": str(hit.id),
                            "text": hit.payload.get("text", ""),
                            "score": float(hit.score),
                        }
                        for hit in result
                    ],
                }
                with driver.lock:
                    driver.trace["searches"].append(row)
                    if driver.service.phase != "diagnostic":
                        driver.last_search = row
                return result

            return wrapped

        def prefetch_factory(original):
            """Wrap recall delivery to record content returned to Hermes."""

            def wrapped(prov, query, *, session_id=""):
                """Record automatic recall for the active question."""
                result = original(prov, query, session_id=session_id)
                with driver.lock:
                    driver.trace["recalls"].append(
                        {
                            "step": driver.service.turn,
                            "phase": driver.service.phase,
                            "query": query,
                            "content": result,
                            "session": driver.session,
                            "ranking": (
                                driver.last_search["results"] if driver.last_search else []
                            ),
                        }
                    )
                return result

            return wrapped

        def sync_factory(original):
            """Wrap completed-turn delivery to support an explicit duplicate-event control."""

            def wrapped(prov, user_content, assistant_content, **kwargs):
                """Remember the host event and forward it unchanged."""
                driver.last_sync = (user_content, assistant_content, dict(kwargs))
                return original(prov, user_content, assistant_content, **kwargs)

            return wrapped

        def tool_factory(original):
            """Wrap memory tools to detect explicit calls during the main path."""

            def wrapped(prov, tool_name, args, **kwargs):
                """Record tool usage and allow only declared operator deletion."""
                if not (tool_name == "qdrant_memory_delete" and driver.trace.get("_deleting")):
                    driver.trace["protocol_violations"].append(
                        {"tool": tool_name, "step": driver.service.turn}
                    )
                return original(prov, tool_name, args, **kwargs)

            return wrapped

        if self.config.get("stage_embedding_faults") is True:
            embedding_cls = importlib.import_module(package + ".embedding").HTTPEmbeddingProvider
            self.wrap(embedding_cls, "_embed", self.wrap_embedding)
        self.wrap(extractor_cls, "extract", extract_factory)
        self.wrap(runtime_cls, "_candidate_plan", plan_factory)
        self.wrap(store_cls, "upsert", upsert_factory)
        self.wrap(store_cls, "search", search_factory)
        self.wrap(provider_cls, "prefetch", prefetch_factory)
        self.wrap(provider_cls, "sync_turn", sync_factory)
        self.wrap(provider_cls, "handle_tool_call", tool_factory)

    def install_registration_hook(self):
        """Instrument providers when Hermes registers them, before initialization."""
        from agent.memory_manager import MemoryManager

        driver = self

        def factory(original):
            """Create a registration wrapper."""

            def wrapped(manager, provider, *args, **kwargs):
                """Attach observers and register the provider with Hermes."""
                driver.instrument(provider)
                return original(manager, provider, *args, **kwargs)

            return wrapped

        self.wrap(MemoryManager, "add_provider", factory)

    def open(self, user="alice", *, subagent=False):
        """Create a real Hermes agent for a fresh session."""
        from run_agent import AIAgent

        self.trace["session_counter"] += 1
        self.session = f"{self.case['id'].lower()}-session-{self.trace['session_counter']}"
        self.user = user
        self.history = []
        self.last_search = None
        params = inspect.signature(AIAgent.__init__).parameters
        kwargs = {
            "base_url": self.service.url + "/v1",
            "api_key": secrets.token_urlsafe(24),
            "provider": "custom",
            "api_mode": "chat_completions",
            "model": self.config["chat_model"],
            "quiet_mode": True,
            "enabled_toolsets": [],
            "skip_context_files": True,
            "skip_background_review": True,
            "session_id": self.session,
            "user_id": user,
            "platform": "subagent" if subagent else "cli",
            "max_iterations": 3,
            "ephemeral_system_prompt": SYSTEM,
            "cwd": str(self.work),
        }
        if subagent:
            kwargs["memory_agent_context"] = "subagent"
        self.agent = AIAgent(**{k: v for k, v in kwargs.items() if k in params})
        manager = getattr(self.agent, "_memory_manager", None)
        self.provider = None
        if manager:
            for provider in manager.providers:
                if getattr(provider, "name", None) == "qdrant-memory":
                    self.provider = provider
        if self.lane["arm"] != "A" and self.provider is None:
            if self.revoked or subagent:
                self.event("provider_unavailable", subagent=subagent)
            else:
                raise RuntimeError(
                    "Hermes did not initialize the configured Qdrant memory provider"
                )
        if self.lane["arm"] == "A" and self.provider is not None:
            raise RuntimeError("No-memory arm unexpectedly loaded the memory provider")
        self.event("session_open", user=user, subagent=subagent)
        self.drain()

    def drain(self):
        """Wait for host and Runtime background work without requesting new recall."""
        if self.agent is None:
            return
        manager = getattr(self.agent, "_memory_manager", None)
        timeout = self.config.get("drain_timeout", 60)
        if manager is not None and hasattr(manager, "flush_pending"):
            if not manager.flush_pending(timeout=timeout):
                raise TimeoutError("Hermes memory manager did not drain")
        if self.provider is not None:
            if not self.provider.wait_idle(timeout):
                state = getattr(self.provider, "lifecycle_state", None)
                if self.revoked:
                    self.event("drain_unavailable", state=str(state))
                else:
                    raise TimeoutError(f"Memory provider did not become idle: {state}")

    def records(self):
        """Read persisted records through the existing provider without creating a writer."""
        if self.provider is None:
            return []
        runtime = getattr(self.provider, "runtime", None)
        if runtime is None:
            return []
        with runtime.lock:
            return [
                {
                    "id": str(row.id),
                    "text": row.payload.get("text", ""),
                    "user": row.payload.get("user_id"),
                    "agent": row.payload.get("agent_id"),
                    "profile": self.profile,
                }
                for row in runtime.store.scroll()
            ]

    def snapshot(self, label):
        """Save a read-only snapshot of the current profile's persisted records."""
        runtime = getattr(self.provider, "runtime", None) if self.provider is not None else None
        if runtime is None and self.profile in self.trace["snapshots"]:
            self.event(label, records=None, unavailable=True)
            return self.all_records()
        rows = self.records()
        self.trace["snapshots"][self.profile] = rows
        self.event(label, records=len(rows))
        return self.all_records()

    def all_records(self):
        """Combine the latest snapshots from all profiles."""
        return [
            row
            for profile in sorted(self.trace["snapshots"])
            for row in self.trace["snapshots"][profile]
        ]

    def close(self):
        """Close the current Hermes agent and release its single writer."""
        if self.agent is None:
            return
        agent = self.agent
        try:
            self.drain()
            self.snapshot("session_snapshot")
        finally:
            try:
                agent.close()
            finally:
                self.agent = None
                self.provider = None
                self.history = []
        self.read_ledger()
        self.event("session_close")

    def read_ledger(self):
        """Read durable event and operation statuses from the profile ledger."""
        path = self.home / "qdrant-memory" / "state.db"
        if not path.exists():
            return
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            result = {}
            for table in ("events", "operations"):
                result[table] = dict(
                    db.execute(f"SELECT status, COUNT(*) FROM {table} GROUP BY status").fetchall()
                )
            self.trace["ledger"][self.profile] = result

    def ensure(self, user):
        """Open a session when none exists or the speaking user changes."""
        if self.agent is not None and self.user != user:
            self.close()
        if self.agent is None:
            self.open(user)

    def converse(self, index, step, mode):
        """Send one user message through the real Hermes conversation loop."""
        user = step.get("user", "alice")
        self.ensure(user)
        self.service.turn = index
        self.service.mode = mode
        self.service.question = step["text"]
        self.service.assistant = step.get("assistant")
        if step.get("fault") == "embed_once" and self.config.get("stage_embedding_faults") is True:
            self.embedding_faults = StageFaultController([FaultSpec(stage="capture_embedding")])
        elif step.get("fault"):
            self.service.set_fault(step["fault"])
        before = len(self.service.calls)
        started = time.monotonic()
        kwargs = {"conversation_history": self.history}
        params = inspect.signature(self.agent.run_conversation).parameters
        if "turn_author" in params:
            kwargs["turn_author"] = {"id": user}
        try:
            result = self.agent.run_conversation(step["text"], **kwargs)
            elapsed = (time.monotonic() - started) * 1000
            self.drain()
            if self.embedding_faults is not None:
                self.embedding_faults.assert_target_stages_exercised()
        finally:
            self.embedding_faults = None
        if not isinstance(result, dict):
            raise RuntimeError("Hermes returned a non-dictionary conversation result")
        answer = result.get("final_response")
        self.history = result.get("messages") or self.history
        calls = [
            c
            for c in self.service.calls[before:]
            if c.get("kind") == "chat" and c.get("turn") == index
        ]
        self.event(
            "turn",
            step=index,
            mode=mode,
            user=user,
            text=step["text"],
            answer=answer,
            latency_ms=round(elapsed, 3),
        )
        if not calls:
            raise RuntimeError(
                f"Hermes completed a turn without a captured conversation request: {answer!r}"
            )
        if step.get("fault", "").endswith("_once"):
            self.service.set_fault(None)
        return answer, calls, elapsed

    def diagnostic(self):
        """Measure later recallability after questions, without feeding results to Hermes."""
        if self.provider is None:
            return
        runtime = getattr(self.provider, "runtime", None)
        if runtime is None:
            return
        previous = self.service.phase
        self.service.phase = "diagnostic"
        try:
            for q in self.trace["questions"]:
                if q.get("diagnostic_done") or q["profile"] != self.profile:
                    continue
                if q["session"] != self.session:
                    continue
                scope_type = type(self.provider.default_scope)
                scope = scope_type(q["user"], self.provider.default_scope.agent_id)
                native = getattr(self.provider, "_native_owner", None)
                if native is not None:
                    scope = native.scope
                    if not native.can_read(scope):
                        q["diagnostic_ranking"] = []
                        q["diagnostic_done"] = True
                        continue
                with runtime.lock:
                    hits = runtime.store.search(q["question"], scope, top_k=8)
                rows = [
                    {
                        "id": str(hit.id),
                        "text": hit.payload.get("text", ""),
                        "user": hit.payload.get("user_id"),
                        "profile": self.profile,
                    }
                    for hit in hits
                ]
                q["diagnostic_ranking"] = rows
                q["diagnostic_done"] = True
                self.trace["later_recallable"].extend(rows)
        finally:
            self.service.phase = previous

    def end_session(self):
        """Collect post-answer diagnostics and close the active session."""
        if self.agent is not None:
            self.diagnostic()
            self.close()

    def run(self):
        """Run steps until a process boundary or the end of the scenario."""
        self.install_registration_hook()
        steps = self.case["steps"]
        index = self.job["start"]
        while index < len(steps):
            step = steps[index]
            op = step["op"]
            profile = step.get("profile", self.profile)
            if profile != self.profile:
                break
            if op in ("restart", "new_session"):
                if not self.trace.get("boundary_seen"):
                    if (
                        self.agent is None
                        and self.lane["arm"] != "A"
                        and any(c["kind"] == "operator_retry" for c in self.trace["controls"])
                    ):
                        self.open("alice")
                    if self.agent is not None:
                        self.drain()
                        self.snapshot("before_boundary")
                    self.trace["before_boundary"] = self.all_records()
                    self.trace["boundary_seen"] = True
                self.end_session()
                self.service.phase = "recall"
                self.event(op)
                index += 1
                if op == "restart":
                    break
                continue

            if op == "say":
                self.converse(index, step, "capture")
            elif op == "prepare":
                self.converse(index, step, "capture")
            elif op == "ask":
                user = step.get("user", "alice")
                self.ensure(user)
                if self.trace.get("boundary_seen") and not self.trace.get("after_boundary_seen"):
                    self.snapshot("after_boundary")
                    self.trace["after_boundary"] = self.all_records()
                    self.trace["after_boundary_seen"] = True
                self.service.phase = "recall"
                recall_start = len(self.trace["recalls"])
                answer, calls, elapsed = self.converse(index, step, "ask")
                first = calls[0]
                context_parts = []
                for call in calls:
                    for message in call.get("messages", []):
                        content = message.get("content", "")
                        # Remove the current question so its wording cannot count as recalled memory.
                        if message.get("role") == "user":
                            content = content.replace(step["text"], "")
                        context_parts.append(content)
                    context_parts.extend(call.get("system_memory", []))
                recalls = self.trace["recalls"][recall_start:]
                ranking = (
                    recalls[0]["ranking"]
                    if recalls and recalls[0]["content"] and self.lane["arm"] != "A"
                    else []
                )
                self.trace["questions"].append(
                    {
                        "step": index,
                        "kind": step["kind"],
                        "question": step["text"],
                        "user": user,
                        "profile": self.profile,
                        "session": self.session,
                        "answer": answer,
                        "context": "\n".join(dict.fromkeys(context_parts)),
                        "memory": first.get("memory", []),
                        "cache": recalls[0]["content"] if recalls else "",
                        "ranking": ranking if self.lane["arm"] != "A" else [],
                        "latency_ms": round(elapsed, 3),
                    }
                )
            elif op == "compress":
                self.ensure("alice")
                before = len(self.history)
                messages, _system = self.agent._compress_context(self.history, None, force=True)
                self.history = messages
                self.session = self.agent.session_id
                self.drain()
                self.event("compression", before=before, after=len(messages))
                if len(messages) >= before:
                    raise RuntimeError(
                        f"Hermes compression did not reduce the conversation ({before} -> {len(messages)})"
                    )
            elif op == "subagent":
                self.end_session()
                self.open(step.get("user", "alice"), subagent=True)
                self.service.assistant = step["report"]
                child = {
                    "text": step["text"],
                    "user": step.get("user", "alice"),
                    "assistant": step["report"],
                }
                answer, _, _ = self.converse(index, child, "subagent")
                self.close()
                self.event("subagent_report", report=answer)
            elif op == "delete":
                self.ensure("alice")
                fact = next(f for f in self.case["facts"] if f["id"] == step["fact"])
                deleted = []
                if self.provider is not None:
                    for row in self.records():
                        if row["user"] == fact["user"] and matches(fact, row["text"]):
                            self.trace["_deleting"] = True
                            try:
                                result = self.provider.handle_tool_call(
                                    "qdrant_memory_delete",
                                    {"id": row["id"]},
                                    session_id=self.agent.session_id,
                                )
                            finally:
                                self.trace["_deleting"] = False
                            parsed = json.loads(result)
                            if "error" in parsed:
                                raise RuntimeError(f"Operator deletion failed: {parsed}")
                            deleted.append(row["id"])
                self.drain()
                self.trace["controls"].append(
                    {
                        "kind": "delete",
                        "fact": fact["id"],
                        "deleted": deleted,
                        "precondition": bool(deleted),
                    }
                )
            elif op == "revoke":
                self.drain()
                policy = self.home / "owner-policy.json"
                document = read_json(policy)
                for client in document["clients"]:
                    client["revoked"] = True
                atomic_json(policy, document)
                policy.chmod(0o600)
                stored = (
                    self.records()
                    if self.provider is not None
                    else self.trace["snapshots"].get(self.profile, [])
                )
                self.revoked = True
                self.trace["revoked"] = True
                self.trace["controls"].append(
                    {"kind": "revoke", "precondition": bool(stored), "records": len(stored)}
                )
            elif op == "replay":
                self.ensure("alice")
                if self.provider is not None and self.last_sync is not None:
                    user_content, assistant_content, kwargs = self.last_sync
                    self.provider.sync_turn(user_content, assistant_content, **kwargs)
                    self.drain()
                self.event("duplicate_event_replay")
            elif op == "recover":
                self.service.set_fault(None)
                if self.provider is not None:
                    self.drain()
                    self.read_ledger()
                    before = json.loads(json.dumps(self.trace["ledger"].get(self.profile, {})))
                    self.provider.ledger.retry_failed()
                    self.trace["controls"].append({"kind": "operator_retry", "before": before})
                self.end_session()
                index += 1
                # Recovery is completed by a fresh process opening the same durable state.
                break
            else:
                raise ValueError(f"Unknown scenario operation: {op}")
            index += 1
        self.end_session()
        return index


def initial_trace():
    """Create an empty serializable scenario trace."""
    return {
        "events": [],
        "candidates": [],
        "admitted": [],
        "rejected": [],
        "writes": [],
        "searches": [],
        "recalls": [],
        "questions": [],
        "calls": [],
        "controls": [],
        "snapshots": {},
        "ledger": {},
        "before_boundary": [],
        "after_boundary": [],
        "later_recallable": [],
        "final_records": [],
        "protocol_violations": [],
        "session_counter": 0,
        "processes": [],
        "resources": {"cpu_seconds": 0.0, "peak_rss_bytes": 0},
    }


def execute_phase(job):
    """Execute one phase and persist its trace even when the host fails."""
    work = Path(job["work"])
    trace = job["trace"]
    config = job["config"]
    home = profile_home(work, job["profile"])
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
    os.chdir(work)
    if job["lane"]["arm"] != "A":
        sys.path.insert(0, str(Path(job["lane"]["source"]).resolve()))
    install_network_guard(config)
    # The embedding fingerprint includes its endpoint, so retain one port across restarts.
    port_file = work / "model-port.json"
    if port_file.exists():
        config = {**config, "_port": read_json(port_file)["port"]}
    service = ModelService(config).start()
    if not port_file.exists():
        atomic_json(port_file, {"port": service.server.server_port})
    service.phase = "recall" if trace.get("boundary_seen") else "capture"
    driver = Driver(job, service)
    started = time.monotonic()
    cpu_start = process_usage()
    result = {"ok": False, "next": job["start"]}
    trace["processes"].append(
        {"pid": os.getpid(), "profile": job["profile"], "start": job["start"]}
    )
    try:
        driver.configure()
        result["next"] = driver.run()
        result["ok"] = True
    except BaseException as exc:
        trace["error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exc(limit=20),
        }
        try:
            if driver.agent is not None:
                driver.close()
        except BaseException as close_exc:
            trace["close_error"] = f"{type(close_exc).__name__}: {close_exc}"
    finally:
        service.close()
        trace["calls"].extend(service.calls)
        trace["final_records"] = driver.all_records()
        cpu_end = process_usage()
        trace["resources"]["cpu_seconds"] += cpu_end[0] - cpu_start[0]
        trace["resources"]["peak_rss_bytes"] = max(trace["resources"]["peak_rss_bytes"], cpu_end[1])
        trace["duration_ms"] = trace.get("duration_ms", 0) + (time.monotonic() - started) * 1000
        trace.pop("_deleting", None)
        result["trace"] = trace
        atomic_json(job["output"], result)
    return result


def next_profile(case, index, previous):
    """Determine the profile used by the next phase."""
    for step in case["steps"][index:]:
        if step.get("profile"):
            return step["profile"]
        if step["op"] not in ("restart", "new_session"):
            return previous
    return previous


def zygote_main(host, mode):
    """Serve phase requests by starting isolated child processes."""
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    if mode == "fork":
        preload(host)
    protocol.write(json.dumps({"ready": True}) + "\n")
    for line in sys.stdin:
        request = json.loads(line)
        if request.get("stop"):
            break
        job_path = request["job"]
        pid = os.fork()
        if pid == 0:
            try:
                os.setsid()
                log = open(request["log"], "a", encoding="utf-8")
                os.dup2(log.fileno(), 1)
                os.dup2(log.fileno(), 2)
                if mode == "exec":
                    os.execv(
                        sys.executable,
                        [
                            sys.executable,
                            "-m",
                            "scripts.natural_eval.worker",
                            "--phase",
                            job_path,
                            "--host",
                            str(host),
                        ],
                    )
                execute_phase(read_json(job_path))
            except BaseException:
                traceback.print_exc()
                os._exit(1)
            os._exit(0)
        protocol.write(json.dumps({"started": pid}) + "\n")
        _, status = os.waitpid(pid, 0)
        protocol.write(json.dumps({"exit": os.waitstatus_to_exitcode(status)}) + "\n")


def main():
    """Run either a persistent phase server or one freshly executed phase."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--phase")
    parser.add_argument("--mode", choices=("fork", "exec"), default="fork")
    args = parser.parse_args()
    if args.phase:
        sys.path.insert(0, args.host)
        execute_phase(read_json(args.phase))
    else:
        zygote_main(args.host, args.mode)


if __name__ == "__main__":
    main()
