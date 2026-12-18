"""Platform scope policy must fail closed and skip native work only for safe changes."""

import importlib.util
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


def test_docs_and_quality_policy_changes_do_not_need_native_platform():
    """Documentation and pure quality policy changes skip native platform jobs."""
    module = _load()
    assert module.classify("runtime-platform", ["docs/ci.md"]) is False
    assert (
        module.classify("runtime-platform", ["README.md", "tests/quality/prompts/v1.md"]) is False
    )
    assert module.classify("runtime-platform", ["qdrant_memory/dedupe.py"]) is False


@pytest.mark.parametrize(
    "files",
    [
        ["pyproject.toml"],
        ["requirements.txt"],
        ["qdrant_memory/plugin.yaml"],
        ["qdrant_memory/qdrant_store.py"],
        ["qdrant_memory/windows_files.py"],
        [".github/workflows/platform-compat.yml"],
        ["tests/test_python_matrix.py"],
        ["unknown/new-file.bin"],
        [],
    ],
)
def test_platform_sensitive_or_unknown_changes_fail_closed(files):
    """Native-sensitive, workflow and unknown changes never skip native checks."""
    module = _load()
    assert module.classify("runtime-platform", files) is True


def test_embedding_scope_is_limited_to_embedding_sensitive_paths():
    """Only embedding-sensitive paths request macOS local-model qualification."""
    module = _load()
    assert module.classify("runtime-embedding", ["docs/ci.md", "qdrant_memory/dedupe.py"]) is False
    assert module.classify("runtime-embedding", ["qdrant_memory/embedding.py"]) is True
    assert module.classify("runtime-embedding", ["qdrant_memory/config.py"]) is True
    assert module.classify("runtime-embedding", ["qdrant_memory/config_schema.py"]) is True
    assert module.classify("runtime-embedding", ["requirements-local.txt"]) is True
    assert module.classify("runtime-embedding", [".github/workflows/local-embedding.yml"]) is True
    assert module.classify("runtime-embedding", [".github/workflows/platform-compat.yml"]) is True
    assert module.classify("runtime-embedding", []) is True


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
    assert "old.txt" in names and "new.txt" in names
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


def test_workflows_consult_the_trusted_scope_before_macos_jobs():
    """Each native-sensitive workflow depends on and honors the trusted scope job."""
    from ruamel.yaml import YAML

    parser = YAML(typ="safe").load
    for name, generic_job, mac_job in (
        ("platform-compat.yml", "local-contracts", "local-contracts-macos"),
        ("standalone.yml", "standalone", "standalone-macos"),
        ("local-embedding.yml", "cpu-model", "cpu-model-macos"),
    ):
        workflow = parser((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))
        assert "scope" in workflow["jobs"], name
        generic = workflow["jobs"][generic_job]
        assert "macos-latest" not in generic["strategy"]["matrix"]["os"], name
        assert "if" not in generic, name
        mac = workflow["jobs"][mac_job]
        assert "scope" in mac.get("needs", []), name
        assert "needs.scope" in mac["if"], name
        assert "strategy" not in mac, name
        assert "macos-latest" in mac["name"], name
        assert mac["runs-on"] == "xcode-27", name
        assert "matrix." not in str(mac), name
        scope_steps = workflow["jobs"]["scope"]["steps"]
        assert any("ci_platform_scope.py" in step.get("run", "") for step in scope_steps), name
