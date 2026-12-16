"""Guard the Python matrix against rebuilding environments with another interpreter."""

import re
import shlex
from pathlib import Path

from ruamel.yaml import YAML

from scripts.verify_ci_python import _expected_pair, _is_within, _version_pair

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
_PYTHON_TARGET = "$(python -c 'import sys; print(sys.executable)')"


def _python_verifier_commands(steps):
    commands = []
    for step in steps:
        for line in step.get("run", "").splitlines():
            try:
                argv = shlex.split(line, comments=True)
            except ValueError:
                continue
            if len(argv) < 2:
                continue

            interpreter = argv[0].replace("\\", "/").rsplit("/", 1)[-1]
            if interpreter.lower().endswith(".exe"):
                interpreter = interpreter[:-4]
            if re.fullmatch(r"python(?:3(?:\.\d+)?)?", interpreter.lower()) is None:
                continue

            script = argv[1].replace("\\", "/")
            if script == "scripts/verify_ci_python.py" or script.endswith(
                "/scripts/verify_ci_python.py"
            ):
                commands.append(line.strip())
    return commands


def test_python_matrix_version_comparison_uses_major_minor_values():
    """The runtime's decorated sys.version string must not affect matrix checks."""
    assert _expected_pair("3.11") == (3, 11)
    assert _version_pair({"version_info": [3, 11], "version": "3.11.9 (main)"}) == (
        3,
        11,
    )


def test_distribution_install_location_must_belong_to_requested_environment(tmp_path):
    """A preinstalled system package must not satisfy a matrix environment check."""
    environment = tmp_path / "venv"
    metadata = environment / "lib" / "python3.11" / "site-packages" / "pkg.dist-info" / "METADATA"
    metadata.parent.mkdir(parents=True)
    metadata.write_text("Name: pkg\n", encoding="utf-8")
    outside = tmp_path / "system" / "pkg.dist-info" / "METADATA"
    outside.parent.mkdir(parents=True)
    outside.write_text("Name: pkg\n", encoding="utf-8")

    assert _is_within(environment, metadata)
    assert not _is_within(environment, outside)


def test_python_verifier_provenance_only_counts_direct_python_commands():
    """Echoes and comments must not satisfy runtime-verifier provenance checks."""
    step = {
        "run": "\n".join(
            (
                "echo python scripts/verify_ci_python.py --expected 3.11",
                "  # python scripts/verify_ci_python.py --expected 3.11",
                "echo 'python scripts/verify_ci_python.py --expected 3.11'",
                "python scripts/verify_ci_python.py --expected 3.11",
                'python3.11 "$GITHUB_WORKSPACE/scripts/verify_ci_python.py" --expected 3.11',
            )
        )
    }

    assert _python_verifier_commands([step]) == [
        "python scripts/verify_ci_python.py --expected 3.11",
        'python3.11 "$GITHUB_WORKSPACE/scripts/verify_ci_python.py" --expected 3.11',
    ]


def test_matrix_builds_pin_the_setup_python_and_report_the_runtime_environment():
    """Every matrix environment build must use and report the selected interpreter."""
    parser = YAML(typ="safe")
    for workflow_name in (
        "ci.yml",
        "platform-compat.yml",
        "upstream-compat.yml",
        "standalone.yml",
    ):
        document = parser.load((WORKFLOWS / workflow_name).read_text(encoding="utf-8"))
        for job in document["jobs"].values():
            steps = job.get("steps", [])
            matrix_python = job.get("strategy", {}).get("matrix", {}).get("python")
            if matrix_python is not None:
                provenance = _python_verifier_commands(steps)
                assert any('"${{ matrix.python }}"' in run for run in provenance), (
                    workflow_name,
                    job.get("name", "unnamed job"),
                )
            builds = [
                step.get("run", "")
                for step in steps
                if "python -m pm.build_env" in step.get("run", "")
                and "--out" in step.get("run", "")
            ]
            if not builds:
                continue
            assert all(_PYTHON_TARGET in run for run in builds), workflow_name
            assert _python_verifier_commands(steps), workflow_name


def test_behavior_workflows_require_the_plugin_distribution_in_the_test_environment():
    """The three host behavior workflows must verify the installed plugin package."""
    parser = YAML(typ="safe")
    for workflow_name in ("ci.yml", "platform-compat.yml", "upstream-compat.yml"):
        document = parser.load((WORKFLOWS / workflow_name).read_text(encoding="utf-8"))
        verifier_calls = [
            step.get("run", "")
            for job in document["jobs"].values()
            for step in job.get("steps", [])
            if "verify_ci_python.py" in step.get("run", "")
            and '--expected "${{ matrix.python }}"' in step.get("run", "")
            and '--environment "$GITHUB_WORKSPACE/.test-env"' in step.get("run", "")
            and "--distribution hermes-plugin-qdrant-memory" in step.get("run", "")
        ]
        expected = 2 if workflow_name == "platform-compat.yml" else 1
        assert len(verifier_calls) == expected, (workflow_name, verifier_calls)
        assert all("--require-distribution" in call for call in verifier_calls), (
            workflow_name,
            verifier_calls,
        )


def test_ci_wheel_verifiers_target_their_distributions():
    """The wheel build and install environments must check their intended packages."""
    parser = YAML(typ="safe")
    document = parser.load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
    wheel_steps = [
        step.get("run", "")
        for job in document["jobs"].values()
        for step in job.get("steps", [])
        if "wheel-build-env" in step.get("run", "") and "wheel-env" in step.get("run", "")
    ]
    assert len(wheel_steps) == 1
    verifier_calls = [
        line.strip()
        for line in wheel_steps[0].splitlines()
        if line.strip().startswith('python "$GITHUB_WORKSPACE/scripts/verify_ci_python.py" ')
    ]
    assert len(verifier_calls) == 2, verifier_calls

    build_calls = [
        call for call in verifier_calls if '--environment "$RUNNER_TEMP/wheel-build-env"' in call
    ]
    install_calls = [
        call for call in verifier_calls if '--environment "$RUNNER_TEMP/wheel-env"' in call
    ]
    assert len(build_calls) == 1, verifier_calls
    assert len(install_calls) == 1, verifier_calls

    build_call = build_calls[0]
    assert '--expected "${{ matrix.python }}"' in build_call
    assert "--distribution setuptools" in build_call
    assert "--require-distribution" in build_call

    install_call = install_calls[0]
    assert '--expected "${{ matrix.python }}"' in install_call
    # The verifier's default distribution is the plugin package.
    assert "--distribution" not in install_call
    assert "--require-distribution" in install_call


def test_macos_matrix_workflows_drop_codex_push_dual_lane():
    """Feature-branch matrices run on pull_request only; push is limited to main."""
    parser = YAML(typ="safe")
    expected_group = "${{ github.event.pull_request.number || github.ref }}"
    prefixes = {
        "standalone.yml": "standalone",
        "platform-compat.yml": "platform-compat",
        "local-embedding.yml": "local-embedding",
    }
    for workflow_name, prefix in prefixes.items():
        document = parser.load((WORKFLOWS / workflow_name).read_text(encoding="utf-8"))
        assert document["on"]["push"]["branches"] == ["main"], workflow_name
        concurrency = document["concurrency"]
        assert concurrency["group"] == f"{prefix}-{expected_group}", workflow_name
        assert concurrency["cancel-in-progress"] is True, workflow_name
