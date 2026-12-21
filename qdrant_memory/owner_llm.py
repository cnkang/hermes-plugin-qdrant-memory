"""Explicit structured LLM adapter for Runtime-owned lifecycle capture."""

import math
import os
from types import SimpleNamespace

import httpx

from .config import validate_url
from .http_response import MAX_OWNER_RESPONSE_BYTES, read_identity_json

_MAX_OWNER_RESPONSE_BYTES = MAX_OWNER_RESPONSE_BYTES


def _reject_non_json_number(value):
    """Reject NaN and Infinity without retaining provider output in the error."""
    raise ValueError("Owner output contains a non-JSON number")


def _finite_json_float(value):
    """Reject exponent overflow as well as explicit non-standard constants."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Owner output contains a non-finite number")
    return number


class OwnerProviderStatus(RuntimeError):
    """The extraction endpoint rejected the request with an HTTP status."""

    def __init__(self, status):
        """Keep only the status code, never the provider body."""
        super().__init__(f"Owner extraction provider returned HTTP {status}")
        self.status_code = status


class OwnerExtractionTruncated(ValueError):
    """The provider stopped at its token budget before a complete answer."""


class OwnerLLM:
    """Implement the existing Extractor facade using a trusted configured endpoint."""

    def __init__(self, cfg, *, secret_reader=None, require_local_validation=False):
        """Require explicit routing; never infer or copy a host's production credentials."""
        if cfg.get("mode") != "override" or cfg.get("provider") != "openai-compatible":
            raise ValueError("Lifecycle Owner requires an explicit openai-compatible LLM override")
        self.model = cfg.get("model")
        self._require_local_validation = require_local_validation
        self.response_format_mode = cfg.get("response_format_mode", "json_schema")
        if not isinstance(self.response_format_mode, str) or self.response_format_mode not in {
            "json_schema",
            "json_object",
            "tool_call",
        }:
            raise ValueError("Unsupported Owner response_format_mode")
        self.max_output_tokens = cfg.get("max_output_tokens", 800)
        if (
            isinstance(self.max_output_tokens, bool)
            or not isinstance(self.max_output_tokens, int)
            or not 1 <= self.max_output_tokens <= 8192
        ):
            raise ValueError("Owner output budget must be an integer between 1 and 8192")
        self.reasoning_effort = cfg.get("reasoning_effort")
        self.provider_require_parameters = cfg.get("provider_require_parameters")
        if self.provider_require_parameters is not None and not isinstance(
            self.provider_require_parameters, bool
        ):
            raise ValueError("provider_require_parameters must be a boolean")
        if self.reasoning_effort is not None and (
            not isinstance(self.reasoning_effort, str)
            or self.reasoning_effort not in {"none", "minimal", "low", "medium", "high", "xhigh"}
        ):
            raise ValueError("Unsupported Owner reasoning effort")
        self.url = cfg.get("base_url", "").rstrip("/") + "/chat/completions"
        reader = os.environ.get if secret_reader is None else secret_reader
        key = reader(cfg.get("api_key_env", "QDRANT_MEMORY_LLM_API_KEY"))
        validate_url(self.url, api_key=key, require_tls=True)
        if not isinstance(self.model, str) or not self.model:
            raise ValueError("An explicit extraction model is required")
        headers = {"Authorization": "Bearer " + key} if key else {}
        self.client = httpx.Client(
            headers=headers, trust_env=False, follow_redirects=False, timeout=30
        )

    def close(self):
        """Release the Owner's HTTP pool after all admitted lifecycle work drains."""
        self.client.close()

    def _request_body(self, instructions, input, json_schema):
        """Build one schema-grounded structured completion request."""
        import json

        # Ground field meanings and numeric bounds in the model's context too.
        # A provider's schema decoder alone need not enforce numeric ranges.
        system = (
            instructions
            + "\n\nReturn JSON that satisfies this schema:\n"
            + json.dumps(json_schema, ensure_ascii=False)
        )
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(input, ensure_ascii=False)},
            ],
            "temperature": 0,
            "max_tokens": self.max_output_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "qdrant_memory", "strict": True, "schema": json_schema},
            },
        }
        if self.response_format_mode == "json_object":
            # Some providers support JSON output without a schema decoder. Keep
            # the full schema in the prompt and enforce it locally before the
            # existing Extractor can admit any memory or acknowledge an event.
            body["response_format"] = {"type": "json_object"}
        elif self.response_format_mode == "tool_call":
            # This function is a structured return envelope, not an executable
            # tool. Accept exactly one named response and validate its arguments.
            del body["response_format"]
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": "qdrant_memory",
                        "description": "Return the requested structured data.",
                        "parameters": json_schema,
                    },
                }
            ]
            body["tool_choice"] = {"type": "function", "function": {"name": "qdrant_memory"}}
        if self.reasoning_effort is not None:
            body["reasoning_effort"] = self.reasoning_effort
        if self.provider_require_parameters is not None:
            body["provider"] = {"require_parameters": self.provider_require_parameters}
        return body

    @staticmethod
    def _tool_arguments(choice):
        """Accept exactly one named structured response and return its arguments."""
        calls = choice["message"].get("tool_calls")
        if (
            not isinstance(calls, list)
            or len(calls) != 1
            or not isinstance(calls[0], dict)
            or calls[0].get("type") != "function"
            or not isinstance(calls[0].get("function"), dict)
            or calls[0]["function"].get("name") != "qdrant_memory"
            or not isinstance(calls[0]["function"].get("arguments"), str)
        ):
            raise ValueError("Owner output must contain one structured function response")
        return calls[0]["function"]["arguments"]

    @staticmethod
    def _validated_payload(value, json_schema):
        """Parse and schema-validate model output without retaining it in errors."""
        import json

        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import ValidationError
        from referencing import Registry

        failure = None
        parsed = None
        try:
            parsed = json.loads(
                value, parse_constant=_reject_non_json_number, parse_float=_finite_json_float
            )
        except ValueError:
            failure = "Owner output is not valid JSON"
        if failure:
            # Raise after leaving the handler so JSONDecodeError.doc cannot
            # survive through the new exception's implicit context chain.
            raise ValueError(failure)
        try:
            # An explicit empty registry prevents external schema lookups.
            Draft202012Validator(json_schema, registry=Registry()).validate(parsed)
        except ValidationError:
            failure = "Owner output does not satisfy the JSON schema"
        if failure:
            # ValidationError also retains model output. An error raised
            # outside its handler has no provider exception as context.
            raise ValueError(failure)
        return parsed

    def completion_envelope(self, instructions, input, json_schema):
        """POST one request and return its bounded, parsed response envelope."""
        with self.client.stream(
            "POST",
            self.url,
            json=self._request_body(instructions, input, json_schema),
            headers={"Accept-Encoding": "identity"},
            follow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise OwnerProviderStatus(response.status_code)
            return read_identity_json(
                response,
                max_bytes=_MAX_OWNER_RESPONSE_BYTES,
                encoding_error="Provider response uses unsupported content encoding",
                size_error="Provider response exceeds the size limit",
                json_error="Provider response is not valid JSON",
            )

    def complete_structured(self, *, instructions, input, json_schema, **kwargs):
        """Return structured output to the existing Extractor validation pipeline."""
        import json

        data = self.completion_envelope(instructions, input, json_schema)
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise OwnerExtractionTruncated(
                "Owner extraction output was truncated; retain the event"
            )
        if self.response_format_mode == "tool_call":
            value = self._tool_arguments(choice)
        else:
            value = choice["message"]["content"]
        if self._require_local_validation or self.response_format_mode != "json_schema":
            parsed = self._validated_payload(value, json_schema)
        else:
            parsed = json.loads(value)
        return SimpleNamespace(parsed=parsed)
