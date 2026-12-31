"""The macOS scope policy covers OS-specific code and fails closed."""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "ci_platform_scope.py"


def _load():
    spec = importlib.util.spec_from_file_location("ci_platform_scope", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "files",
    [
        ["docs/ci.md", "README.md"],
        ["qdrant_memory/provider.py", "qdrant_memory/runtime.py", "tests/test_provider.py"],
        ["pyproject.toml", "requirements.txt"],
        [".github/workflows/ci.yml"],
        ["unknown/new-file.bin"],
    ],
)
def test_platform_independent_changes_do_not_request_macos(files):
    """Linux, Windows and the main push cover changes without OS-specific behavior."""
    assert _load().classify("runtime-platform", files) is False


@pytest.mark.parametrize(
    "files",
    [
        ["qdrant_memory/ownership.py"],
        ["docs/ci.md", "qdrant_memory/shared_security.py"],
        [".github/scripts/ci_platform_scope.py"],
        [".github/workflows/platform-compat.yml"],
        [],
    ],
)
def test_os_specific_policy_or_empty_changes_request_macos(files):
    """OS-specific code, the policy itself and an unknown change set need macOS."""
    assert _load().classify("runtime-platform", files) is True


def test_every_os_specific_module_is_listed_in_the_policy():
    """A module that starts using an OS-dependent primitive must be listed."""
    primitives = re.compile(
        r"portalocker|fcntl|O_NOFOLLOW|dir_fd|getuid|darwin|platform\.system|AF_UNIX|os\.fork"
        r"|signal\.signal|journal_mode|SO_REUSEADDR"
    )
    modules = [
        path.relative_to(ROOT).as_posix()
        for path in sorted((ROOT / "qdrant_memory").rglob("*.py"))
        if primitives.search(path.read_text(encoding="utf-8"))
    ]
    assert modules
    module = _load()
    assert [name for name in modules if not module.classify("runtime-platform", [name])] == []


def test_diff_handles_renames_and_deletions_without_skipping(tmp_path):
    """Rename/delete paths are returned and empty diffs still require native work."""
    import subprocess

    module = _load()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "old.txt").write_text("old", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "old.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=CI",
            "-c",
            "user.email=ci@example.invalid",
            "commit",
            "-qm",
            "base",
        ],
        check=True,
    )
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run(["git", "-C", str(repo), "mv", "old.txt", "new.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=CI",
            "-c",
            "user.email=ci@example.invalid",
            "commit",
            "-qm",
            "rename",
        ],
        check=True,
    )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    names = module._git_files(repo, base, head)
    assert "old.txt" in names
    assert "new.txt" in names
    assert module.classify("runtime-platform", module._git_files(repo, head, head)) is True


def test_main_cli_fails_closed_when_git_diff_is_unavailable(tmp_path, capsys):
    """A git diff failure must print true rather than skipping native jobs."""
    module = _load()
    assert (
        module.main(
            [
                "--profile",
                "runtime-platform",
                "--repo",
                str(tmp_path),
                "--base",
                "bad",
                "--head",
                "bad",
            ]
        )
        == 0
    )
    assert capsys.readouterr().out.strip() == "true"


def _workflow(name):
    from ruamel.yaml import YAML

    text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
    return YAML(typ="safe").load(text)


def test_only_platform_compatibility_can_start_macos_for_a_pull_request():
    """One macOS job follows the trusted scope; the others are weekly or manual."""
    jobs = _workflow("platform-compat.yml")["jobs"]
    mac = jobs["local-contracts-macos"]
    assert mac["needs"] == "scope"
    assert "needs.scope.outputs.native == 'true'" in mac["if"]
    assert any("ci_platform_scope.py" in step.get("run", "") for step in jobs["scope"]["steps"])
    for name, job in (
        ("standalone.yml", "standalone-macos"),
        ("local-embedding.yml", "cpu-model-macos"),
    ):
        workflow = _workflow(name)
        assert {"schedule", "workflow_dispatch"} <= set(workflow["on"]), name
        assert workflow["jobs"][job]["if"] == (
            "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
        ), name
        # A push to main skips this macOS job, so it must not cancel a run that has it.
        assert "${{ github.event_name }}" in workflow["concurrency"]["group"], name


def test_macos_jobs_are_separate_from_unconditional_linux_and_windows_jobs():
    """Limiting macOS must not make the Linux or Windows matrix conditional."""
    for name, generic_job, mac_job in (
        ("platform-compat.yml", "local-contracts", "local-contracts-macos"),
        ("standalone.yml", "standalone", "standalone-macos"),
        ("local-embedding.yml", "cpu-model", "cpu-model-macos"),
    ):
        jobs = _workflow(name)["jobs"]
        generic = jobs[generic_job]
        assert generic["strategy"]["matrix"]["os"] == ["ubuntu-24.04", "windows-latest"], name
        assert "if" not in generic, name
        mac = jobs[mac_job]
        assert "strategy" not in mac, name
        assert "macos-latest" in mac["name"], name
        assert mac["runs-on"] == "xcode-27", name
        assert "matrix." not in str(mac), name
