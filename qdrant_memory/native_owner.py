"""Opt-in Owner hosted by the existing Native Provider and host LLM Runtime."""

import logging
from pathlib import Path

from .config import secret
from .credential_detector import CredentialContentError
from .shared_service import SharedOwner, load_policy, load_policy_document, make_server

LOG = logging.getLogger(__name__)


_NATIVE_SETTING_KEYS = frozenset(
    {
        "enabled",
        "policy",
        "port",
        "private_token_env",
        "shared_capture_token_envs",
        "remote_port",
        "allowed_hosts",
        "enable_lifecycle",
    }
)


def _checked_policy_path(home, value):
    """Resolve an Owner policy document and confine it to its private home."""
    policy = Path(value.get("policy", ""))
    if not policy.is_absolute():
        policy = Path(home) / policy
    from .private_paths import checked_absolute_path

    policy = checked_absolute_path(policy.absolute())
    if not policy.is_relative_to(Path(home).resolve()):
        raise ValueError("Native Owner policy must be inside its private home")
    return policy


def _loopback_port(port, message):
    """Reject boolean, non-integer or out-of-range loopback port values."""
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError(message)
    return port


def _check_credential_env_names(value):
    """Require explicit credential environment names for every admitted token."""
    names = [value.get("private_token_env"), *value.get("shared_capture_token_envs", [])]
    import re

    if not all(
        isinstance(name, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", name) for name in names
    ):
        raise ValueError("Native Owner requires credential environment names")


def _check_lifecycle_settings(value):
    """Require an explicit lifecycle flag and the protected gateway it depends on."""
    if not isinstance(value.get("enable_lifecycle", False), bool):
        raise ValueError("Native lifecycle flag must be boolean")
    if value.get("enable_lifecycle", False) and "remote_port" not in value:
        raise ValueError("Native lifecycle events require the protected MCP gateway")


def _check_remote_port(value, document):
    """Require a protected destination before exposing a remote MCP loopback port."""
    if "remote_port" not in value:
        return
    remote_port = value["remote_port"]
    if (
        isinstance(remote_port, bool)
        or not isinstance(remote_port, int)
        or not 0 <= remote_port <= 65535
        or document.get("destination") is None
    ):
        raise ValueError("Native remote MCP requires a protected policy and a loopback port")


def load_native_settings(home, value):
    """Validate an explicit local Owner role before opening any private resources."""
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("enabled", False), bool):
        raise ValueError("Invalid native_owner configuration")
    if not value.get("enabled", False):
        return None
    if set(value) - _NATIVE_SETTING_KEYS:
        raise ValueError("Unsupported native_owner setting")
    policy = _checked_policy_path(home, value)
    port = _loopback_port(value.get("port", 8765), "Invalid Native Owner loopback port")
    _check_credential_env_names(value)
    document = load_policy_document(policy)
    _check_lifecycle_settings(value)
    _check_remote_port(value, document)
    return {**value, "home": Path(home), "policy": policy, "document": document, "port": port}


class NativeOwner:
    """Share one host-owned Runtime; never acquire a second store, lease or Ledger."""

    def __init__(self, runtime, settings, user_id, *, ready_check=None):
        """Recover requests and resolve the explicitly selected Native private grant."""
        from contextvars import copy_context

        self.settings = settings
        binding = settings["document"].get("destination")

        def admission():
            from .shared_security import validate_destination

            validate_destination(settings["home"], runtime.cfg, binding)

        self.owner = SharedOwner(
            runtime,
            settings["document"]["clients"],
            grant_loader=lambda: load_policy(settings["policy"]),
            admission_check=admission if binding is not None else None,
            execution_context=copy_context(),
            ready_check=ready_check,
        )
        grant = self.owner.authenticate(secret(settings["private_token_env"]))
        if (
            grant["owner_id"] != user_id
            or grant["visibility"] != "private"
            or grant["permission"] != "write"
            or "logical_agent_id" not in grant
        ):
            raise ValueError("Native Owner requires its own writable device-bound private grant")
        self.scope = self.owner.scope(grant)
        self.lifecycle = None
        if settings.get("enable_lifecycle", False):
            from .owner_lifecycle import OwnerLifecycle

            self.lifecycle = OwnerLifecycle(self.owner)
            if self.lifecycle.recover():
                raise RuntimeError("Native Owner lifecycle requires recovery before admission")
        self.server = self.thread = None
        self.remote = self.remote_thread = self.remote_socket = None
        self.url = None
        self.denied_captures = 0

    def start(self):
        """Bind loopback only after recovery and complete initialization."""
        from agent.memory_provider import spawn_context_thread

        self.server = make_server(self.owner, self.settings["port"])
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = spawn_context_thread(
            self.server.serve_forever, name="native-memory-owner", daemon=False
        )
        self.thread.start()
        if "remote_port" in self.settings:
            import socket
            import time

            import uvicorn

            from .remote_gateway import LISTENER_OPTIONS, create_gateway

            app = create_gateway(
                self.owner,
                allowed_hosts=self.settings.get("allowed_hosts", []),
                lifecycle=self.lifecycle,
            )
            self.remote_socket = socket.socket()
            self.remote_socket.bind(("127.0.0.1", self.settings["remote_port"]))
            self.remote_socket.listen(128)
            self.remote = uvicorn.Server(
                uvicorn.Config(
                    app,
                    **LISTENER_OPTIONS,
                )
            )
            self.remote_thread = spawn_context_thread(
                self.remote.run,
                name="native-memory-mcp",
                kwargs={"sockets": [self.remote_socket]},
                daemon=False,
            )
            self.remote_thread.start()
            deadline = time.monotonic() + 10
            while (
                not self.remote.started
                and self.remote_thread.is_alive()
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            if not self.remote.started:
                raise RuntimeError("Native HTTP MCP listener failed startup")

    def close(self):
        """Drain every request before the Native worker closes its Runtime resources."""
        if self.remote is not None:
            self.remote.should_exit = True
            if self.remote_thread is not None:
                self.remote_thread.join()
            self.remote = None
        if self.remote_socket is not None:
            self.remote_socket.close()
            self.remote_socket = None
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join()
            self.server = None

    def token(self):
        """Resolve the current scoped Native credential; never expose it in diagnostics."""
        return secret(self.settings["private_token_env"])

    def can_read(self, scope):
        """Recheck the current device grant before delivering private cached recall."""
        if self.owner.blocked:
            return False
        try:
            grant = self.owner.authenticate(self.token())
            return (
                scope == self.scope == self.owner.scope(grant) and grant["visibility"] == "private"
            )
        except Exception:
            return False

    def events(self, value, *, include_shared=True):
        """Bind new permitted turns to private and explicitly approved project spaces."""
        if value["scope"] != self.scope.as_dict():
            # Includes neutral mixed-history checkpoints: no local write fallback
            # may bypass the sole Native grant. The Provider records unadmitted failure.
            raise PermissionError("Native Owner memory is limited to its owner scope")
        result = []
        for index, name in enumerate(self._capture_names(value, include_shared)):
            try:
                grant = self._capture_grant(name, index)
            except PermissionError:
                if not index:
                    raise
                self._deny_capture(index)
                continue
            result.append(
                {
                    **value,
                    "source": "owner_lifecycle",
                    "scope": self.owner.scope(grant).as_dict(),
                    "owner_authority": self._capture_authority(grant),
                }
            )
        return result

    def _capture_names(self, value, include_shared):
        """List the credential names permitted to bind this turn."""
        names = [self.settings["private_token_env"]]
        if include_shared and value["kind"] == "turn":
            names += self.settings.get("shared_capture_token_envs", [])
        return names

    def _capture_grant(self, name, index):
        """Authenticate one capture rule and enforce its admission boundary."""
        grant = self.owner.authenticate(secret(name))
        if not index and self.owner.scope(grant) != self.scope:
            raise PermissionError(
                "Native private identity changed; explicit reconfiguration required"
            )
        if (
            grant["owner_id"] != self.scope.user_id
            or grant["permission"] != "write"
            or "logical_agent_id" not in grant
            or (
                index
                and (
                    grant["visibility"] not in {"project", "shared"}
                    or not grant.get("capture_rule_id")
                )
            )
        ):
            raise PermissionError("Native automatic capture rule is unavailable")
        return grant

    def _capture_authority(self, grant):
        """Retain only the grant fields that scope later Owner records."""
        authority = {
            key: grant[key]
            for key in (
                "principal",
                "owner_id",
                "space_id",
                "visibility",
                "logical_agent_id",
                "device_id",
            )
        }
        authority["capture_rule_id"] = grant.get("capture_rule_id", "private-default")
        return authority

    def _deny_capture(self, index):
        """Count and log one shared capture rule that cannot admit this turn."""
        self.denied_captures += 1
        self.owner.runtime.ledger.increment("native_shared_capture_denied")
        LOG.info("native_shared_capture decision=deny rule_index=%d", index)

    def _defer_capture(self, index):
        """Count one authorized shared rule dropped because the backlog is full."""
        self.owner.runtime.ledger.increment("native_shared_capture_backlog_full")
        LOG.info("native_shared_capture decision=backlog_full rule_index=%d", index)

    def reauthorize_pending(self):
        """Recover same-scope input, cancelling foreign unadmitted input after retry."""
        import json

        ledger = self.owner.runtime.ledger
        for row in ledger.iter_rows("events"):
            value = json.loads(row["payload_json"])
            if value.get("source") != "native_owner_unadmitted":
                continue
            if value.get("scope") != self.scope.as_dict():
                # Never bind unadmitted input to a different identity. Cancellation,
                # payload erasure and its counter share one guarded CAS transaction.
                ledger.discard_unadmitted_event(row["event_id"])
                continue
            try:
                ledger.require_credential_free(value)
                captured = self.events(value, include_shared=False)[0]
                ledger.prepare_event(row["event_id"], captured)
            except CredentialContentError:
                # Leave legacy input available for operator reconciliation.
                continue
