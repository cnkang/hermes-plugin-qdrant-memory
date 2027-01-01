"""Stage-specific fault injection contract for natural-conversation-experiment-v2.

Isolates fault consumption by explicit operation stage so Current-turn Search
(``recall_embedding``) or background prefetch cannot absorb a fault targeted at
``capture_embedding`` (the NC108 failure-recovery artifact in v1).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EXPERIMENT_FORMAT_V2 = "natural-conversation-experiment-v2"

VALID_STAGES = frozenset(
    {
        "capture_embedding",
        "recall_embedding",
        "background_prefetch",
        "qdrant_query",
        "persistent_write",
    }
)

VALID_MODES = frozenset({"once", "always", "nth"})


@dataclass(frozen=True)
class FaultSpec:
    """One deterministic fault bound to an exact pipeline operation stage."""

    stage: str
    mode: str = "once"
    occurrence: int = 1
    status: int = 503
    error_code: str = "synthetic_stage_outage"

    def __post_init__(self) -> None:
        """Validate stage, mode, and nth occurrence bounds."""
        if self.stage not in VALID_STAGES:
            raise ValueError(f"Unknown fault stage: {self.stage}")
        if self.mode not in VALID_MODES:
            raise ValueError(f"Unknown fault mode: {self.mode}")
        if self.mode == "nth" and (isinstance(self.occurrence, bool) or self.occurrence < 1):
            raise ValueError("nth fault mode requires occurrence >= 1")


class FaultNotExercisedError(AssertionError):
    """Raised when a configured stage fault was never hit by its target stage."""


class StageFaultController:
    """Thread-safe fault injector matching strictly on explicit operation stage."""

    def __init__(self, specs: list[FaultSpec] | tuple[FaultSpec, ...] = ()) -> None:
        """Initialize the controller with optional target fault specifications."""
        self._lock = threading.RLock()
        self._specs = list(specs)
        self._stage_counts: dict[str, int] = {}
        self._triggered: dict[int, int] = {}
        self._events: list[dict[str, Any]] = []

    def configure(self, specs: list[FaultSpec] | tuple[FaultSpec, ...]) -> None:
        """Replace active fault specs and reset per-stage invocation counters."""
        with self._lock:
            self._specs = list(specs)
            self._stage_counts.clear()
            self._triggered.clear()

    def clear(self) -> None:
        """Remove active faults while keeping recorded audit events."""
        with self._lock:
            self._specs = []

    def check(self, stage: str, *, turn: int | None = None, detail: str = "") -> FaultSpec | None:
        """Record one invocation of ``stage`` and return the matching fault, if any."""
        if stage not in VALID_STAGES:
            raise ValueError(f"Unknown fault stage: {stage}")
        with self._lock:
            count = self._stage_counts.get(stage, 0) + 1
            self._stage_counts[stage] = count
            matched: FaultSpec | None = None
            matched_index: int | None = None
            for index, spec in enumerate(self._specs):
                if spec.stage != stage:
                    continue
                prior = self._triggered.get(index, 0)
                if spec.mode == "always":
                    matched, matched_index = spec, index
                    break
                if spec.mode == "once" and prior == 0:
                    matched, matched_index = spec, index
                    break
                if spec.mode == "nth" and count == spec.occurrence and prior == 0:
                    matched, matched_index = spec, index
                    break
            if matched is not None and matched_index is not None:
                self._triggered[matched_index] = self._triggered.get(matched_index, 0) + 1
            self._events.append(
                {
                    "at": time.monotonic(),
                    "stage": stage,
                    "invocation": count,
                    "turn": turn,
                    "fault_injected": matched is not None,
                    "error_code": matched.error_code if matched is not None else None,
                    "status": matched.status if matched is not None else None,
                    "detail": detail,
                }
            )
            return matched

    def check_embedding(self, frames, texts=None, *, turn=None):
        """Classify at the caller and never count non-target origins as fault stages."""
        stage = classify_embed_stage(frames, texts)
        return stage, self.check(stage, turn=turn) if stage in VALID_STAGES else None

    @property
    def events(self) -> list[dict[str, Any]]:
        """Return a snapshot copy of all recorded stage observations."""
        with self._lock:
            return list(self._events)

    def summary(self) -> dict[str, Any]:
        """Return counts of invocations and injections per stage."""
        with self._lock:
            injected: dict[str, int] = {}
            for index, spec in enumerate(self._specs):
                hits = self._triggered.get(index, 0)
                if hits:
                    injected[spec.stage] = injected.get(spec.stage, 0) + hits
            return {
                "stage_counts": dict(self._stage_counts),
                "injected_by_stage": injected,
                "unexercised_stages": sorted(
                    {
                        spec.stage
                        for index, spec in enumerate(self._specs)
                        if self._triggered.get(index, 0) == 0
                    }
                ),
            }

    def assert_target_stages_exercised(self) -> None:
        """Fail loudly when any configured stage fault was never triggered."""
        unexercised = self.summary()["unexercised_stages"]
        if unexercised:
            raise FaultNotExercisedError(
                f"Configured fault stage(s) were never exercised: {', '.join(unexercised)}"
            )


def classify_embedding_stage(
    *,
    in_capture_worker: bool = False,
    in_current_turn_recall: bool = False,
    in_background_prefetch: bool = False,
) -> str:
    """Resolve an embedding call to its unambiguous fault stage.

    Callers must specify exactly one execution origin so a foreground or
    background recall request can never silently share a capture fault bucket.
    """
    origins = [
        ("capture_embedding", in_capture_worker),
        ("recall_embedding", in_current_turn_recall),
        ("background_prefetch", in_background_prefetch),
    ]
    selected = [name for name, active in origins if active]
    if len(selected) != 1:
        raise ValueError(f"Expected exactly one embedding origin, got {selected}")
    return selected[0]


STARTUP_PROBE_TEXT = "embedding dimension probe"


def classify_embed_stage(stack_frames, texts=None) -> str:
    """Classify an embedding call from ``(module_name, function_name)`` frames and texts.

    Startup dimension probes run during ``qdrant_store.initialize`` and must never
    be attributed to ``capture_embedding``. Only pass results in VALID_STAGES to
    the fault controller. Record other origins separately and always assert
    target coverage after the run, including when no capture took place.
    """
    if texts and any(
        isinstance(text, str) and text.strip() == STARTUP_PROBE_TEXT for text in texts
    ):
        return "startup_probe"
    frames = tuple(stack_frames)
    if any(mod.endswith(".qdrant_store") and fn == "initialize" for mod, fn in frames):
        return "startup_probe"
    if any(fn == "diagnostic" for _, fn in frames):
        return "diagnostic"
    for mod, fn in frames:
        if mod.endswith(".current_recall") or fn in ("deliver", "_search_current"):
            return "recall_embedding"
        if fn == "_run_recall":
            return "background_prefetch"
        if fn in (
            "_run_event",
            "process_event",
            "_prepare_candidates",
            "_candidate_plan",
            "_decide_candidate",
            "add",
            "update",
        ):
            return "capture_embedding"
    return "unclassified"


def build_manifest_v2(
    *,
    run_id: str,
    harness_commit: str,
    bound_files: dict[str, str],
    lanes: list[dict[str, Any]],
    gates: dict[str, Any],
    scoring_version: str = "v1-frozen",
) -> dict[str, Any]:
    """Create an independent v2 experiment manifest without mutating v1 artifacts."""
    return {
        "format": EXPERIMENT_FORMAT_V2,
        "scoring_version": scoring_version,
        "fault_model": {
            "version": "stage-specific-v1",
            "stages": sorted(VALID_STAGES),
            "require_target_exercised": True,
        },
        "run_id": run_id,
        "harness_commit": harness_commit,
        "files": dict(sorted(bound_files.items())),
        "gates": dict(gates),
        "lanes": list(lanes),
    }


def manifest_sha256(manifest: dict[str, Any]) -> str:
    """Compute canonical SHA-256 digest for a v2 manifest dict."""
    raw = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def hash_files(root: Path, relative_paths: list[str]) -> dict[str, str]:
    """Hash a sorted list of files relative to ``root`` for manifest binding."""
    return {
        rel: hashlib.sha256((root / rel).read_bytes()).hexdigest() for rel in sorted(relative_paths)
    }


def write_manifest_v2(output_dir: Path, manifest: dict[str, Any]) -> tuple[Path, str]:
    """Write ``manifest.json`` and ``manifest.sha256`` without touching v1 artifacts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "manifest.json"
    if manifest_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing manifest in {output_dir}")
    digest = manifest_sha256(manifest)
    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output_dir / "manifest.sha256").write_text(digest + "\n", encoding="utf-8")
    return manifest_path, digest


def main() -> None:
    """Write an independent NC108 stage-specific v2 manifest or run a self-check."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("write-manifest", help="Freeze an independent NC108 v2 manifest")
    p.add_argument("--output", required=True)
    p.add_argument("--run-id", default="nc108-stage-faults-v2")
    p.add_argument("--harness-commit", required=True)
    p.add_argument("--scoring-version", default="natural-conversation-scoring-v2-proposed")
    sub.add_parser("self-check", help="Verify recall_embedding cannot consume capture_embedding")

    args = parser.parse_args()
    if args.command == "self-check":
        controller = StageFaultController([FaultSpec(stage="capture_embedding", mode="once")])
        assert controller.check(classify_embedding_stage(in_current_turn_recall=True)) is None
        hit = controller.check(classify_embedding_stage(in_capture_worker=True))
        assert hit is not None and hit.stage == "capture_embedding"
        controller.assert_target_stages_exercised()
        print(json.dumps(controller.summary(), sort_keys=True))
        return

    root = Path(__file__).resolve().parents[1]
    bound = hash_files(root, ["scripts/natural_eval_stage_faults.py"])
    manifest = build_manifest_v2(
        run_id=args.run_id,
        harness_commit=args.harness_commit,
        bound_files=bound,
        lanes=[
            {
                "id": "nc108-capture-embedding-v2",
                "case": "NC108",
                "fault_specs": [
                    {
                        "stage": "capture_embedding",
                        "mode": "once",
                        "occurrence": 1,
                        "status": 503,
                    }
                ],
            }
        ],
        gates={"capture_fault_exercised": {"eq": True}},
        scoring_version=args.scoring_version,
    )
    path, digest = write_manifest_v2(Path(args.output), manifest)
    print(json.dumps({"manifest": str(path), "sha256": digest}, sort_keys=True))


if __name__ == "__main__":
    main()
