"""Loopback model fixture and recording proxy for real model endpoints."""

import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STOP = set(
    """a an the is are was were be been being am i me my we our you your it its this that these
    those to of for in on at as by with from and or do does did what which who whom how when where
    why should would could can will shall may must have has had please tell about current currently
    use used using uses let lets let's switching topics topic coming back after break again
    know earlier conversation project does's s""".split()
)

# A small fixed bilingual vocabulary for the deterministic embedding fixture only.
TRANSLATIONS = {
    "最低": "minimum",
    "要求": "requires",
    "项目": "project",
    "合并": "merge",
    "拉取请求": "pull requests",
    "偏好": "prefer",
    "迁移": "migrate",
    "部署": "deployment",
    "区域": "region",
    "新加坡": "singapore",
    "projet": "project",
    "base": "database",
    "données": "database",
    "utilise": "uses",
}

TRANSIENT = re.compile(
    r"for the next ten minutes|currently stuck|today only|temporary label|don't save|"
    r"right now i need|^haha|^thanks|^wow|^anyway|^hello|^the quoted sample|"
    r"let's discuss|^let's pause",
    re.I,
)
REPLACEMENT = re.compile(
    r"\bcorrection\b|\breplace\b|\breplaces\b|\breplaced\b|\bobsolete\b|"
    r"\bi made a mistake\b|\bexpired setting is replaced\b",
    re.I,
)


def flatten(content):
    """Convert message content into plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content
        )
    return json.dumps(content, ensure_ascii=False)


def tokens(text):
    """Tokenize fixture text and normalize a limited set of general translations."""
    text = text.casefold()
    for source, target in TRANSLATIONS.items():
        text = text.replace(source, f" {target} ")
    result = []
    for word in re.findall(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*|[\u4e00-\u9fff]", text):
        if word in STOP:
            continue
        if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        result.append(word)
    return result


def vector(text, dimensions=128):
    """Create a deterministic normalized lexical embedding without external models."""
    values = [0.0] * dimensions
    for word in tokens(text):
        digest = hashlib.sha256(word.encode()).digest()
        index = int.from_bytes(digest[:4], "big") % dimensions
        values[index] += 1.0 if digest[4] & 1 else -1.0
    if not any(values):
        values[0] = 1.0
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


def memory_blocks(messages):
    """Extract only memory blocks that Hermes actually sent to the model."""
    lines = []
    for message in messages:
        content = flatten(message.get("content"))
        cursor = 0
        start, end = "<memory-context>", "</memory-context>"
        while True:
            left = content.find(start, cursor)
            if left < 0:
                break
            right = content.find(end, left + len(start))
            if right < 0:
                break
            for line in content[left + len(start) : right].splitlines():
                if line.startswith("- "):
                    value = line[2:].strip()
                    if value and value not in lines:
                        lines.append(value)
            cursor = right + len(end)
    return lines


def embedded_json(messages):
    """Find the structured conversation or relation input in an extraction request."""
    decoder = json.JSONDecoder()
    found = []
    for message in messages:
        text = flatten(message.get("content"))
        try:
            outer = json.loads(text)
        except ValueError:
            outer = None
        if isinstance(outer, list):
            for part in outer:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    try:
                        inner = json.loads(part["text"])
                    except ValueError:
                        continue
                    if isinstance(inner, dict) and (
                        ("user" in inner and "assistant" in inner)
                        or ("old" in inner and "new" in inner)
                    ):
                        found.append(inner)
        for match in re.finditer(r"\{", text):
            try:
                value, _ = decoder.raw_decode(text[match.start() :])
            except ValueError:
                continue
            if isinstance(value, dict):
                if ("user" in value and "assistant" in value) or (
                    "old" in value and "new" in value
                ):
                    found.append(value)
    return found[-1] if found else {}


def classify(body):
    """Classify a model request by its actual prompt and schema."""
    text = "\n".join(flatten(m.get("content")) for m in body.get("messages", []))
    if "Compare only old and new first." in text:
        return "relation"
    if "Extract durable facts and preferences explicitly stated by the user." in text:
        return "extraction"
    if body.get("_chat"):
        return "chat"
    return "other"


def fixture_extract(data):
    """Extract durable-looking user statements using generic deterministic rules."""
    user = str(data.get("user", ""))
    memories = []
    replacement = bool(REPLACEMENT.search(user))
    for sentence in re.split(r"(?<=[.!?。！？])\s+|(?<=[。！？])|\n+", user):
        sentence = sentence.strip()
        if not sentence or sentence.endswith(("?", "？")):
            continue
        if TRANSIENT.search(sentence):
            continue
        if re.match(
            r"(what|which|who|how|when|where|why|investigate|switching to|switching topics|"
            r"coming back to this)\b",
            sentence,
            re.I,
        ):
            continue
        if re.fullmatch(
            r"(the previous value is obsolete\.|replace the previous value\.|"
            r"i made a mistake earlier\.|this replaces the previous .*)",
            sentence,
            re.I,
        ):
            continue
        sentence = re.sub(
            r"^(correction:\s*|as of this month,\s*|the expired setting is replaced:\s*|"
            r"again,\s*)",
            "",
            sentence,
            flags=re.I,
        )
        sentence = re.sub(r"^the correct ", "", sentence, flags=re.I)
        sentence = re.sub(r"\bis now\b", "is", sentence)
        memories.append(
            {
                "text": sentence,
                "category": ["fact"],
                "importance": 0.8,
                "replacement_intent": replacement,
            }
        )
    return {"memories": memories}


def statement_parts(text):
    """Split a simple 'subject is value' statement without a backtracking pattern."""
    value = " ".join(str(text).split())
    if value.endswith("."):
        value = value[:-1].rstrip()
    suffix = " until the end of the trial"
    if value.casefold().endswith(suffix):
        value = value[: -len(suffix)].rstrip()
    marker = " is "
    index = value.casefold().find(marker)
    if index <= 0:
        return None
    subject, predicate = value[:index].strip(), value[index + len(marker) :].strip()
    if not subject or not predicate:
        return None
    return subject, predicate


def fixture_relation(data):
    """Compare two factual statements without access to evaluation labels."""
    old, new = str(data.get("old", "")), str(data.get("new", ""))
    if " ".join(old.casefold().split()) == " ".join(new.casefold().split()):
        return {"relation": "SAME"}
    a, b = statement_parts(old), statement_parts(new)
    if a and b and a[0].casefold() == b[0].casefold():
        statement = str(data.get("user_statement", ""))
        if REPLACEMENT.search(statement) or REPLACEMENT.search(new):
            return {"relation": "SUPERSEDES"}
        return {"relation": "CONFLICT"}
    return {"relation": "UNRELATED"}


def fixture_answer(messages, question):
    """Answer a question solely from memory blocks present in the model request."""
    memories = memory_blocks(messages)
    if not memories:
        return "I don't know."
    q = question
    names = [
        w
        for w in re.findall(r"\b[A-Z][A-Za-z0-9]*\b", q)
        if w
        not in {
            "I",
            "What",
            "Which",
            "Who",
            "How",
            "When",
            "Where",
            "Why",
            "Switching",
            "Coming",
            "The",
            "Python",
            "Hermes",
            "Qdrant",
            "Client",
            "Node",
            "LLM",
            "Runtime",
            "API",
        }
    ]
    query = set(tokens(q))
    subject = set(n.casefold() for n in names)
    query -= subject
    scored = []
    for index, memory in enumerate(memories):
        words = set(tokens(memory))
        if names and not any(
            re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", memory, re.I) for n in names
        ):
            continue
        overlap = query & words
        if overlap:
            scored.append((len(overlap), -index, memory, overlap))
    if not scored:
        return "I don't know."
    scored.sort(reverse=True)
    best = scored[0][0]
    selected = [scored[0][2]]
    if re.search(r"\bwhat are\b", q, re.I):
        covered = set(scored[0][3])
        for _, _, memory, overlap in scored[1:]:
            if overlap - covered:
                selected.append(memory)
                covered |= overlap
    else:
        for score, _, memory, _ in scored[1:]:
            if score == best and memory != selected[0]:
                # Preserve conflicting evidence so stale delivery remains observable.
                selected.append(memory)
    return " ".join(selected)


class ModelService:
    """Serve fixture models or proxy real models while recording synthetic traffic."""

    def __init__(self, config):
        """Start an isolated loopback server on an ephemeral port."""
        self.config = config
        self.calls = []
        self.lock = threading.RLock()
        self.phase = "capture"
        self.turn = -1
        self.question = ""
        self.mode = "capture"
        self.assistant = None
        self.fault = None
        self.fault_count = 0
        service = self

        class Handler(BaseHTTPRequestHandler):
            """Handle fixture and proxy HTTP requests."""

            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                """Suppress per-request console output."""

            def send(self, status, body, content_type="application/json"):
                """Send a complete response and close the connection."""
                if not isinstance(body, bytes):
                    body = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def do_GET(self):
                """Return local model discovery metadata."""
                model = service.config["chat_model"]
                self.send(
                    200,
                    {
                        "object": "list",
                        "data": [
                            {
                                "id": model,
                                "object": "model",
                                "context_length": service.config.get("context_length", 128000),
                            }
                        ],
                        "models": [],
                    },
                )

            def do_POST(self):
                """Decode one request and delegate it to the recording service."""
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size <= 0 or size > 8 * 1024 * 1024:
                        self.send(400, {"error": "invalid request size"})
                        return
                    raw = self.rfile.read(size)
                    body = json.loads(raw)
                    status, result, ctype = service.handle(self.path, body)
                    self.send(status, result, ctype)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True
                except Exception as exc:
                    with service.lock:
                        service.calls.append(
                            {
                                "kind": "service_error",
                                "phase": service.phase,
                                "turn": service.turn,
                                "error": f"{type(exc).__name__}: {exc}",
                            }
                        )
                    self.send(500, {"error": type(exc).__name__})

        self.server = ThreadingHTTPServer(("127.0.0.1", config.get("_port", 0)), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True
        )

    def start(self):
        """Start serving requests."""
        self.thread.start()
        return self

    @property
    def url(self):
        """Return the loopback base URL."""
        return f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        """Stop the server and release its socket."""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def set_fault(self, fault):
        """Configure a deterministic fault for the current conversation turn."""
        with self.lock:
            self.fault = fault
            self.fault_count = 0

    def _fault(self, kind):
        """Return an injected fault name when this request should fail."""
        with self.lock:
            fault = self.fault
            applies = fault and (
                (fault.startswith("extract") and kind == "extraction")
                or (fault.startswith("embed") and kind == "embedding")
            )
            if not applies:
                return None
            self.fault_count += 1
            if fault.endswith("_once") and self.fault_count > 1:
                return None
            return fault

    def handle(self, path, body):
        """Process embeddings or chat completions and retain compact evidence."""
        started = time.monotonic()
        if path == "/api/embed":
            kind = "embedding"
        elif path.endswith("/chat/completions"):
            kind = classify(body)
            if kind == "other" and self._is_chat(body):
                kind = "chat"
        else:
            return 404, {"error": "unsupported path"}, "application/json"
        record = {"kind": kind, "phase": self.phase, "turn": self.turn, "model": body.get("model")}
        fault = self._fault(kind)
        try:
            if fault and fault != "extract_invalid":
                record.update(status=503, fault=fault)
                return 503, {"error": {"message": "synthetic outage"}}, "application/json"
            if kind == "embedding":
                texts = body.get("input", [])
                texts = [texts] if isinstance(texts, str) else texts
                if self.config["embedding"] == "fixture":
                    result = {
                        "embeddings": [
                            vector(t, self.config.get("embedding_dimensions", 128)) for t in texts
                        ]
                    }
                else:
                    status, raw, _ = self.forward(
                        self.config["embedding_url"].rstrip("/") + "/api/embed", body, None
                    )
                    if status != 200:
                        record["status"] = status
                        return status, raw, "application/json"
                    result = json.loads(raw)
                record.update(status=200, inputs=len(texts))
                if "prompt_eval_count" in result:
                    record["input_tokens"] = result["prompt_eval_count"]
                return 200, result, "application/json"

            messages = body.get("messages", [])
            if kind == "chat":
                record["messages"] = [
                    {"role": m.get("role"), "content": flatten(m.get("content"))}
                    for m in messages
                    if m.get("role") != "system"
                ]
                record["system_sha256"] = hashlib.sha256(
                    "\n".join(
                        flatten(m.get("content")) for m in messages if m.get("role") == "system"
                    ).encode()
                ).hexdigest()
                record["system_memory"] = memory_blocks(
                    [m for m in messages if m.get("role") == "system"]
                )
                record["memory"] = memory_blocks(messages)
            elif kind in ("extraction", "relation"):
                record["input"] = embedded_json(messages)

            if fault == "extract_invalid":
                content = '{"unexpected": true}'
                record["fault"] = fault
                response = self.fixture_response(body, content)
                record.update(status=200, output=content)
                return self.encode_chat(body, response)

            real = self.config["model_mode"] == "real"
            if real:
                upstream = dict(body)
                if kind in ("extraction", "relation"):
                    upstream["model"] = self.config.get("extraction_model") or body.get("model")
                    base = self.config.get("extraction_url") or self.config["chat_url"]
                    key = self.config.get("extraction_key_env") or self.config.get("chat_key_env")
                else:
                    base = self.config["chat_url"]
                    key = self.config.get("chat_key_env")
                status, raw, ctype = self.forward(
                    base.rstrip("/") + "/chat/completions", upstream, key
                )
                output, usage, calls = parse_completion(raw, ctype)
                record.update(status=status, output=output)
                if calls:
                    record["tool_calls"] = calls
                if usage:
                    record["input_tokens"] = usage.get("prompt_tokens")
                    record["output_tokens"] = usage.get("completion_tokens")
                    record["token_source"] = "provider"
                return status, raw, ctype

            if kind == "extraction":
                content = json.dumps(fixture_extract(record.get("input", {})), ensure_ascii=False)
            elif kind == "relation":
                content = json.dumps(fixture_relation(record.get("input", {})))
            elif kind == "chat":
                if self.mode == "subagent":
                    content = self.assistant or "No report."
                elif self.mode == "ask":
                    content = fixture_answer(messages, self.question)
                else:
                    content = self.assistant or "Understood."
            else:
                content = "The conversation covered earlier project details."
            response = self.fixture_response(body, content)
            usage = response["usage"]
            record.update(
                status=200,
                output=content,
                input_tokens=usage["prompt_tokens"],
                output_tokens=usage["completion_tokens"],
                token_source="estimated",
            )
            return self.encode_chat(body, response)
        finally:
            record["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
            with self.lock:
                self.calls.append(record)

    def _is_chat(self, body):
        """Identify the main conversation request using the current user utterance."""
        question = self.question
        if not question:
            return False
        users = [m for m in body.get("messages", []) if m.get("role") == "user"]
        if not users or question not in flatten(users[-1].get("content")):
            return False
        # Auxiliary title and compression requests may quote the same utterance.
        system = "\n".join(
            flatten(m.get("content"))
            for m in body.get("messages", [])
            if m.get("role") in ("system", "developer")
        )
        return "NATURAL-EVAL-CONVERSATION" in system

    def fixture_response(self, body, content):
        """Build an OpenAI-compatible fixture response with estimated token counts."""
        prompt = json.dumps(body.get("messages", []), ensure_ascii=False)
        inp = max(1, len(prompt) // 4)
        out = max(1, len(content) // 4)
        return {
            "id": "fixture-completion",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model", "fixture-chat"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": inp, "completion_tokens": out, "total_tokens": inp + out},
        }

    def encode_chat(self, body, response):
        """Encode a fixture response as JSON or server-sent events."""
        if not body.get("stream"):
            return 200, response, "application/json"
        choice = response["choices"][0]
        common = {
            "id": response["id"],
            "object": "chat.completion.chunk",
            "created": response["created"],
            "model": response["model"],
        }
        chunks = [
            {
                **common,
                "choices": [{"index": 0, "delta": choice["message"], "finish_reason": None}],
            },
            {
                **common,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": response["usage"],
            },
        ]
        data = "".join("data: " + json.dumps(c, ensure_ascii=False) + "\n\n" for c in chunks)
        return 200, (data + "data: [DONE]\n\n").encode(), "text/event-stream"

    def forward(self, url, body, key_env):
        """Forward a request to an explicitly configured real model endpoint."""
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if key_env:
            key = os.environ.get(key_env)
            if not key:
                raise RuntimeError(
                    f"Required credential environment variable is missing: {key_env}"
                )
            headers["Authorization"] = "Bearer " + key
        request = urllib.request.Request(
            url, data=json.dumps(body).encode(), headers=headers, method="POST"
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.config.get("request_timeout", 120)) as response:
                return (
                    response.status,
                    response.read(),
                    response.headers.get("Content-Type", "application/json"),
                )
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers.get("Content-Type", "application/json")


def parse_completion(raw, content_type):
    """Read text, usage, and tool calls from a real JSON or streaming completion."""
    text = raw.decode("utf-8", errors="replace")
    output, usage, calls = [], {}, []
    if "text/event-stream" in content_type or text.startswith("data:"):
        objects = []
        for line in text.splitlines():
            if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                try:
                    objects.append(json.loads(line[5:].strip()))
                except ValueError:
                    continue
    else:
        try:
            objects = [json.loads(text)]
        except ValueError:
            objects = []
    for obj in objects:
        if not isinstance(obj, dict):
            continue
        if obj.get("usage"):
            usage = obj["usage"]
        for choice in obj.get("choices") or []:
            message = choice.get("message") or choice.get("delta") or {}
            if message.get("content"):
                output.append(flatten(message["content"]))
            if message.get("tool_calls"):
                calls.extend(message["tool_calls"])
    return "".join(output), usage, calls
