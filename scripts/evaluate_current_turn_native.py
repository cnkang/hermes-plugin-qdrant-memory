"""Trace real Hermes conversations through Qdrant memory into a local model endpoint."""

import argparse
import functools
import json
import os
import secrets
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def main():
    """Run disposable native conversations for each requested host platform."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--platforms", nargs="+", default=["cli", "telegram", "tui", "desktop"])
    parser.add_argument("--current-turn", action="store_true")
    parser.add_argument("--timeout", type=float, default=0.15)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)

    with tempfile.TemporaryDirectory(prefix="current-turn-native-") as temporary:
        home = Path(temporary)
        os.environ["HOME"] = str(home)
        os.environ["HERMES_HOME"] = str(home)
        os.environ["NO_PROXY"] = "127.0.0.1,localhost"
        return run(args, home)


def run(args, home):
    """Execute the trace after isolating the process profile."""
    import agent
    import run_agent
    from agent.memory_manager import MemoryManager

    import qdrant_memory
    from scripts.evaluate_current_turn import Harness, load_frozen

    data = load_frozen("development")
    trace = []
    requests = []
    lock = threading.Lock()
    state = {"phase": "setup", "tool": None}

    def record(event, **values):
        """Append an ordered trace event from any thread."""
        with lock:
            trace.append(
                {
                    "seq": len(trace),
                    "time": time.monotonic(),
                    "phase": state["phase"],
                    "thread": threading.current_thread().name,
                    "event": event,
                    **values,
                }
            )

    class Handler(BaseHTTPRequestHandler):
        """Serve deterministic OpenAI-compatible responses and capture requests."""

        def log_message(self, *unused):
            """Suppress HTTP access logs."""

        def do_GET(self):
            """Return a minimal local model listing."""
            body = json.dumps({"data": [{"id": "test-model", "object": "model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            """Capture the model request and optionally request an explicit memory search."""
            length = int(self.headers.get("Content-Length", 0))
            request = json.loads(self.rfile.read(length) or b"{}")
            messages = request.get("messages", [])
            users = [m for m in messages if m.get("role") == "user"]
            current = users[-1].get("content", "") if users else ""
            entry = {
                "phase": state["phase"],
                "path": self.path,
                "current_user": current,
                "user_messages": [m.get("content", "") for m in users],
                "tool_messages": [
                    m.get("content", "") for m in messages if m.get("role") == "tool"
                ],
            }
            requests.append(entry)
            record("llm_request", current_user=current)
            message = {"role": "assistant", "content": "Acknowledged."}
            finish = "stop"
            if state["tool"] and any(
                t.get("function", {}).get("name") == "qdrant_memory_search"
                for t in request.get("tools", [])
            ):
                query = state["tool"]
                state["tool"] = None
                message = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_memory",
                            "type": "function",
                            "function": {
                                "name": "qdrant_memory_search",
                                "arguments": json.dumps({"query": query}),
                            },
                        }
                    ],
                }
                finish = "tool_calls"
            if request.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                delta = dict(message)
                if "tool_calls" in delta:
                    delta["tool_calls"] = [
                        {"index": i, **call} for i, call in enumerate(delta["tool_calls"])
                    ]
                chunks = [
                    {
                        "id": "m",
                        "object": "chat.completion.chunk",
                        "model": "test-model",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    },
                    {
                        "id": "m",
                        "object": "chat.completion.chunk",
                        "model": "test-model",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 2,
                            "total_tokens": 12,
                        },
                    },
                ]
                for chunk in chunks:
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            else:
                body = json.dumps(
                    {
                        "id": "m",
                        "object": "chat.completion",
                        "model": "test-model",
                        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 2,
                            "total_tokens": 12,
                        },
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    # The localhost fixture needs only a non-empty client credential, never a real key.
    mock_api_key = secrets.token_urlsafe(32)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def wrap(obj, name, label=None):
        """Instrument an existing method without changing its behavior."""
        original = getattr(obj, name)

        @functools.wraps(original)
        def traced(*a, **kw):
            """Record arguments and selected return values around the original call."""
            values = {
                "args": [str(x)[:500] for x in a],
                "kwargs": {
                    k: str(v)[:500] for k, v in kw.items() if k in {"session_id", "author_id"}
                },
            }
            record((label or name) + ":start", **values)
            try:
                result = original(*a, **kw)
            except Exception as exc:
                record((label or name) + ":error", error=type(exc).__name__)
                raise
            extra = {}
            if name in {"prefetch", "handle_tool_call"}:
                extra["result"] = result
            record((label or name) + ":end", **extra)
            return result

        setattr(obj, name, traced)

    results = []
    try:
        for surface in args.platforms:
            state["phase"] = surface + ":setup"
            profile = home / surface
            profile.mkdir()
            h = Harness(data, profile)
            session = "native-" + surface
            h.p.on_session_switch(session, user_id="alice", reset=True)
            hosts = []

            def attach(current_session):
                """Attach the existing provider to a real Hermes agent."""
                p = h.p
                if args.current_turn:
                    p.cfg["search"]["current_turn"] = {
                        "enabled": True,
                        "timeout_seconds": args.timeout,
                        "min_score": 0.65,
                    }
                for name in (
                    "on_turn_start",
                    "prefetch",
                    "queue_prefetch",
                    "sync_turn",
                    "on_session_switch",
                    "on_pre_compress",
                    "handle_tool_call",
                ):
                    wrap(p, name, "provider." + name)
                wrap(h.embedder, "embed_query", "embedding.query")
                wrap(h.embedder, "embed_documents", "embedding.documents")
                wrap(p.store, "search", "qdrant.search")
                manager = MemoryManager()
                manager.add_provider(p)
                host = run_agent.AIAgent(
                    api_key=mock_api_key,
                    base_url=f"http://127.0.0.1:{server.server_address[1]}/v1",
                    provider="openai-compat",
                    model="test-model",
                    max_iterations=4,
                    enabled_toolsets=[],
                    quiet_mode=True,
                    skip_context_files=True,
                    skip_memory=True,
                    save_trajectories=False,
                    platform=surface,
                    session_id=current_session,
                )
                host._memory_manager = manager
                hosts.append((host, manager))
                return host, manager

            def drain(manager):
                """Wait for host and provider background work between measured turns."""
                assert manager.flush_pending(timeout=10)
                assert h.p.wait_idle(10)

            history = []

            def turn(host, manager, label, query, **kwargs):
                """Run one native conversation turn and capture its model-visible memory."""
                nonlocal history
                state["phase"] = surface + ":" + label
                record("user_input", query=query)
                begin = len(requests)
                if surface == "telegram" and "turn_author" not in kwargs:
                    kwargs["turn_author"] = {"id": "alice", "name": "Alice", "is_bot": False}
                result = host.run_conversation(
                    query, conversation_history=history, task_id=host.session_id, **kwargs
                )
                history = result.get("messages") or []
                drain(manager)
                captured = requests[begin:]
                results.append(
                    {
                        "platform": surface,
                        "turn": label,
                        "query": query,
                        "session": host.session_id,
                        "final_response": result.get("final_response"),
                        "error": result.get("error"),
                        "requests": captured,
                        "cache": {key: value[1][0] for key, value in h.p._cache.items()},
                    }
                )

            try:
                host, manager = attach(session)
                turn(host, manager, "first", "What is the Atlas database setup?")
                turn(host, manager, "repeat", "What is the Atlas database setup?")
                turn(host, manager, "switch-topic", "What is the Borealis cache setup?")
                turn(host, manager, "followup", "为什么当时没有采用它？")
                turn(host, manager, "cross-language", "Atlas 的数据库是什么？")
                turn(host, manager, "trivial", "thanks")

                memory = next(m for m in data["memories"] if m["id"] == "d-A-db")
                state["phase"] = surface + ":correct"
                corrected = "Atlas database now uses MariaDB."
                h.p.handle_tool_call(
                    "qdrant_memory_update",
                    {"id": str(h.identifier(memory)), "text": corrected},
                    session_id=host.session_id,
                )
                turn(host, manager, "after-correction", "What is the Atlas database setup?")
                state["phase"] = surface + ":delete"
                h.p.handle_tool_call(
                    "qdrant_memory_delete",
                    {"id": str(h.identifier(memory))},
                    session_id=host.session_id,
                )
                turn(host, manager, "after-delete", "What is the Atlas database setup?")

                if surface == "telegram":
                    turn(
                        host,
                        manager,
                        "identity-change",
                        "What is the Borealis cache setup?",
                        turn_author={"id": "bob", "name": "Bob", "is_bot": False},
                    )

                state["phase"] = surface + ":restart"
                manager.shutdown_all()
                hosts.clear()
                h.close()
                h.open(session)
                host, manager = attach(session)
                history = []
                turn(host, manager, "restart", "What is the Cobalt authentication setup?")

                # Expose the existing search tool to verify the explicit fallback on the wire.
                from agent.memory_manager_tools import inject_memory_provider_tools

                host.enabled_toolsets = ["memory"]
                host.tools = []
                host.valid_tool_names = set()
                inject_memory_provider_tools(host)
                state["tool"] = "Cobalt authentication"
                turn(host, manager, "explicit-tool", "Do you remember Cobalt authentication?")
                state["tool"] = None
            except Exception as exc:
                import traceback

                results.append(
                    {
                        "platform": surface,
                        "phase": state["phase"],
                        "error": f"{type(exc).__name__}: {exc}",
                        "traceback": traceback.format_exc(),
                    }
                )
            finally:
                for _, manager in hosts:
                    try:
                        manager.shutdown_all()
                    except Exception:
                        pass
                try:
                    h.close()
                except Exception as exc:
                    results.append({"platform": surface, "cleanup_error": str(exc)})
    finally:
        server.shutdown()
        server.server_close()

    host_root = Path(agent.__file__).resolve().parents[1]
    commit = subprocess.check_output(
        ["git", "-C", str(host_root), "rev-parse", "HEAD"], text=True
    ).strip()
    output = {
        "host_commit": commit,
        "host_path": str(host_root),
        "plugin_path": str(Path(qdrant_memory.__file__).resolve()),
        "current_turn": args.current_turn,
        "current_turn_timeout_seconds": args.timeout if args.current_turn else None,
        "evidence": (
            "Real Hermes AIAgent.run_conversation and MemoryManager, real provider and embedded "
            "Qdrant; deterministic embedding and localhost model fixture. Platform labels select "
            "the agent platform; interactive CLI, messaging transport and Desktop UI are not driven."
        ),
        "results": results,
        "trace": trace,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(output, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return int(any(r.get("error") or r.get("cleanup_error") for r in results))


if __name__ == "__main__":
    code = main()
    # Some Hermes versions leave non-daemon host threads alive after the trace is saved.
    import sys

    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
