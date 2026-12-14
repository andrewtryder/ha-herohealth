"""Offline tests for hardened herohealth SDK dependency update automation."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
_UPDATE_SCRIPT = REPO_ROOT / "scripts" / "update_sdk.py"
_SPEC = importlib.util.spec_from_file_location("update_sdk", _UPDATE_SCRIPT)
assert _SPEC and _SPEC.loader
update_sdk = importlib.util.module_from_spec(_SPEC)
sys.modules["update_sdk"] = update_sdk
_SPEC.loader.exec_module(update_sdk)

_PIN_SCRIPT = REPO_ROOT / "scripts" / "check_sdk_pin.py"
_PIN_SPEC = importlib.util.spec_from_file_location("check_sdk_pin", _PIN_SCRIPT)
assert _PIN_SPEC and _PIN_SPEC.loader
check_sdk_pin = importlib.util.module_from_spec(_PIN_SPEC)
_PIN_SPEC.loader.exec_module(check_sdk_pin)


def _dist(packagetype: str = "bdist_wheel", *, yanked: bool = False) -> dict[str, Any]:
    return {"packagetype": packagetype, "yanked": yanked}


def test_select_target_version_unchanged_skips_pr():
    pypi = {
        "info": {"version": "0.3.0"},
        "releases": {"0.3.0": [_dist("bdist_wheel"), _dist("sdist")]},
    }
    decision = update_sdk.select_target_version("0.3.0", pypi)
    assert decision.current == "0.3.0"
    assert decision.target == "0.3.0"
    assert decision.changed is False


def test_select_target_version_filters_prerelease_yanked_and_empty_releases():
    pypi = {
        "info": {"version": "0.4.0a1"},
        "releases": {
            "0.3.0": [_dist()],
            "0.3.1": [_dist("sdist")],
            "0.3.2": [_dist("bdist_wheel", yanked=True)],
            "0.3.3": [],
            "0.3.4": [{"packagetype": "other", "yanked": False}],
            "0.4.0rc1": [_dist()],
            "0.4.0a1": [_dist()],
        },
    }
    decision = update_sdk.select_target_version("0.3.0", pypi)
    assert decision.target == "0.3.1"
    assert decision.changed is True


def test_select_target_version_requested_validation():
    pypi = {
        "releases": {
            "0.3.0": [_dist()],
            "0.3.1": [_dist()],
            "0.3.2": [_dist(yanked=True)],
            "0.3.3": [],
        }
    }

    assert update_sdk.select_target_version("0.3.0", pypi, "0.3.0").changed is False
    assert update_sdk.select_target_version("0.3.0", pypi, "0.3.1").changed is True

    for bad in ("0.3.2", "0.3.3", "0.9.9", "0.4.0a1", "not-a-version"):
        with pytest.raises(ValueError):
            update_sdk.select_target_version("0.3.0", pypi, bad)


def test_update_pin_files_coordinates_manifest_and_pyproject(tmp_path: Path):
    manifest_dir = tmp_path / "custom_components" / "hero_health"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "manifest.json").write_text(
        json.dumps(
            {
                "domain": "hero_health",
                "requirements": ["herohealth==0.3.0", "other==1.0.0"],
                "version": "0.8.0",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "ha-herohealth"\n'
        'dependencies = [\n  "herohealth==0.3.0",\n]\n',
        encoding="utf-8",
    )

    update_sdk.update_pin_files(tmp_path, "0.3.1")
    assert check_sdk_pin.verify_sdk_pin(tmp_path, skip_lock_check=True) == "0.3.1"

    manifest = json.loads((manifest_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["requirements"] == ["herohealth==0.3.1", "other==1.0.0"]


def test_evaluate_branch_safety_cases():
    bot_commit = {
        "author_name": update_sdk.BOT_NAME,
        "author_email": update_sdk.BOT_EMAIL,
        "committer_name": update_sdk.BOT_NAME,
        "committer_email": update_sdk.BOT_EMAIL,
        "subject": "fix(deps): update herohealth to 0.3.1",
    }
    managed = set(update_sdk.MANAGED_PATHS)

    # Fresh create
    plan = update_sdk.evaluate_branch_safety(
        target_version="0.3.1",
        open_prs=[],
        remote_branch_exists=False,
        remote_sha=None,
        remote_has_common_ancestor=False,
        remote_commits=[],
        remote_changed_files=set(),
        files_identical_to_remote=False,
        remote_based_on_base=False,
    )
    assert plan.action == "create"
    assert plan.branch == "deps/herohealth-sdk"
    assert plan.title == "fix(deps): update herohealth to 0.3.1"

    # Competing legacy versioned PR prevents duplicate PRs
    conflict = update_sdk.evaluate_branch_safety(
        target_version="0.3.2",
        open_prs=[
            {"number": 90, "headRefName": "deps/herohealth-0.3.1", "title": "old"}
        ],
        remote_branch_exists=False,
        remote_sha=None,
        remote_has_common_ancestor=False,
        remote_commits=[],
        remote_changed_files=set(),
        files_identical_to_remote=False,
        remote_based_on_base=False,
    )
    assert conflict.action == "skip_conflict"

    # No-op when open PR is already identical on latest base
    noop = update_sdk.evaluate_branch_safety(
        target_version="0.3.1",
        open_prs=[
            {
                "number": 91,
                "headRefName": "deps/herohealth-sdk",
                "title": "fix(deps): update herohealth to 0.3.1",
            }
        ],
        remote_branch_exists=True,
        remote_sha="abc123",
        remote_has_common_ancestor=True,
        remote_commits=[bot_commit],
        remote_changed_files=managed,
        files_identical_to_remote=True,
        remote_based_on_base=True,
    )
    assert noop.action == "noop"

    # Manual commit on bot branch is never overwritten
    manual = update_sdk.evaluate_branch_safety(
        target_version="0.3.2",
        open_prs=[
            {
                "number": 91,
                "headRefName": "deps/herohealth-sdk",
                "title": "fix(deps): update herohealth to 0.3.1",
            }
        ],
        remote_branch_exists=True,
        remote_sha="abc123",
        remote_has_common_ancestor=True,
        remote_commits=[
            bot_commit,
            {
                "author_name": "Maintainer",
                "author_email": "maintainer@example.invalid",
                "committer_name": "Maintainer",
                "committer_email": "maintainer@example.invalid",
                "subject": "fix: tweak something",
            },
        ],
        remote_changed_files=managed,
        files_identical_to_remote=False,
        remote_based_on_base=True,
    )
    assert manual.action == "skip_manual_changes"

    # Unrelated file touched on branch is never overwritten
    unmanaged = update_sdk.evaluate_branch_safety(
        target_version="0.3.2",
        open_prs=[],
        remote_branch_exists=True,
        remote_sha="abc123",
        remote_has_common_ancestor=True,
        remote_commits=[bot_commit],
        remote_changed_files=managed | {"custom_components/hero_health/__init__.py"},
        files_identical_to_remote=False,
        remote_based_on_base=True,
    )
    assert unmanaged.action == "skip_manual_changes"

    # Orphan branch with no common ancestor is never overwritten
    orphan = update_sdk.evaluate_branch_safety(
        target_version="0.3.2",
        open_prs=[],
        remote_branch_exists=True,
        remote_sha="abc123",
        remote_has_common_ancestor=False,
        remote_commits=[],
        remote_changed_files=set(),
        files_identical_to_remote=False,
        remote_based_on_base=False,
    )
    assert orphan.action == "skip_manual_changes"

    # Purely bot-owned outdated branch is safely updated
    update = update_sdk.evaluate_branch_safety(
        target_version="0.3.2",
        open_prs=[
            {
                "number": 91,
                "headRefName": "deps/herohealth-sdk",
                "title": "fix(deps): update herohealth to 0.3.1",
            }
        ],
        remote_branch_exists=True,
        remote_sha="abc123",
        remote_has_common_ancestor=True,
        remote_commits=[bot_commit],
        remote_changed_files=managed,
        files_identical_to_remote=False,
        remote_based_on_base=True,
    )
    assert update.action == "update"
    assert update.existing_pr == "91"
    assert update.remote_sha == "abc123"


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    merged_env = {**os.environ, **env} if env else None
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=merged_env,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def test_inspect_git_and_plan_pr_protects_maintainer_commits(tmp_path: Path):
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(origin))
    _git(tmp_path, "clone", str(origin), str(work))

    bot_env = {
        "GIT_AUTHOR_NAME": update_sdk.BOT_NAME,
        "GIT_AUTHOR_EMAIL": update_sdk.BOT_EMAIL,
        "GIT_COMMITTER_NAME": update_sdk.BOT_NAME,
        "GIT_COMMITTER_EMAIL": update_sdk.BOT_EMAIL,
    }
    human_env = {
        "GIT_AUTHOR_NAME": "Andrew",
        "GIT_AUTHOR_EMAIL": "andrew@example.invalid",
        "GIT_COMMITTER_NAME": "Andrew",
        "GIT_COMMITTER_EMAIL": "andrew@example.invalid",
    }

    (work / "custom_components" / "hero_health").mkdir(parents=True)
    (work / "custom_components" / "hero_health" / "manifest.json").write_text(
        '{"requirements": ["herohealth==0.3.0"]}\n', encoding="utf-8"
    )
    (work / "pyproject.toml").write_text(
        'dependencies = ["herohealth==0.3.0"]\n', encoding="utf-8"
    )
    (work / "uv.lock").write_text('version = "0.3.0"\n', encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "chore: base", env=human_env)
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")
    base_sha = _git(work, "rev-parse", "HEAD")

    # Create bot branch on origin
    _git(work, "checkout", "-b", update_sdk.CANONICAL_BRANCH)
    (work / "custom_components" / "hero_health" / "manifest.json").write_text(
        '{"requirements": ["herohealth==0.3.1"]}\n', encoding="utf-8"
    )
    _git(work, "add", ".")
    _git(work, "commit", "-m", "fix(deps): update herohealth to 0.3.1", env=bot_env)
    _git(work, "push", "-u", "origin", update_sdk.CANONICAL_BRANCH)

    # Back on main with updated 0.3.2 files in working tree
    _git(work, "checkout", "main")
    (work / "custom_components" / "hero_health" / "manifest.json").write_text(
        '{"requirements": ["herohealth==0.3.2"]}\n', encoding="utf-8"
    )
    open_prs = [
        {
            "number": 12,
            "headRefName": update_sdk.CANONICAL_BRANCH,
            "title": "fix(deps): update herohealth to 0.3.1",
        }
    ]
    plan = update_sdk.inspect_git_and_plan_pr(
        work,
        current_version="0.3.0",
        target_version="0.3.2",
        base_sha=base_sha,
        open_prs=open_prs,
    )
    assert plan.action == "update"
    assert plan.existing_pr == "12"

    # Now add a human commit on the bot branch in origin
    _git(work, "checkout", "--", ".")
    _git(work, "checkout", update_sdk.CANONICAL_BRANCH)
    (work / "README.md").write_text("manual note\n", encoding="utf-8")
    _git(work, "add", "README.md")
    _git(work, "commit", "-m", "docs: manual note", env=human_env)
    _git(work, "push", "origin", update_sdk.CANONICAL_BRANCH)
    _git(work, "fetch", "origin")
    _git(work, "checkout", "main")
    (work / "custom_components" / "hero_health" / "manifest.json").write_text(
        '{"requirements": ["herohealth==0.3.2"]}\n', encoding="utf-8"
    )

    blocked = update_sdk.inspect_git_and_plan_pr(
        work,
        current_version="0.3.0",
        target_version="0.3.2",
        base_sha=base_sha,
        open_prs=open_prs,
    )
    assert blocked.action == "skip_manual_changes"


def test_pr_title_triggers_release_please_patch_and_passes_semantic_check():
    title = update_sdk.build_pr_title("0.3.1")
    assert title == "fix(deps): update herohealth to 0.3.1"

    semantic_wf = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "semantic-pr-title.yml").read_text(
            encoding="utf-8"
        )
    )
    step = semantic_wf["jobs"]["semantic-pr-title"]["steps"][0]
    allowed_types = {t.strip() for t in step["with"]["types"].splitlines() if t.strip()}
    subject_pattern = re.compile(step["with"]["subjectPattern"])

    match = re.fullmatch(r"^([a-z]+)\(([a-z-]+)\): (.+)$", title)
    assert match is not None
    commit_type, scope, subject = match.groups()
    assert commit_type in allowed_types
    assert commit_type == "fix"
    assert scope == "deps"
    assert subject_pattern.fullmatch(subject)

    rp_cfg = json.loads(
        (REPO_ROOT / "release-please-config.json").read_text(encoding="utf-8")
    )
    pkg_cfg = rp_cfg["packages"]["."]
    assert pkg_cfg["release-type"] == "simple"
    assert not set(pkg_cfg.get("exclude-paths", [])) & update_sdk.MANAGED_PATHS


def test_update_workflow_enforces_privilege_separation():
    wf_path = REPO_ROOT / ".github" / "workflows" / "update-herohealth-sdk.yml"
    raw = wf_path.read_text(encoding="utf-8")
    wf = yaml.safe_load(raw)

    assert "build(deps):" not in raw
    assert "gh pr merge" not in raw
    assert wf["permissions"] == {}

    jobs = wf["jobs"]
    prep = jobs["prepare-and-validate"]
    open_pr = jobs["open-pr"]

    assert prep["permissions"] == {"contents": "read"}
    assert "RELEASE_PLEASE_TOKEN" not in json.dumps(prep)

    assert open_pr["needs"] == ["prepare-and-validate"]
    assert open_pr["permissions"] == {"contents": "read", "pull-requests": "read"}

    push_steps = [
        step for step in open_pr["steps"] if "RELEASE_PLEASE_TOKEN" in json.dumps(step)
    ]
    assert len(push_steps) == 1
    push_step = push_steps[0]
    assert push_step["env"]["GH_TOKEN"] == "${{ secrets.RELEASE_PLEASE_TOKEN }}"
    for forbidden in ("python", "uv ", "pytest", "pre-commit", "ruff"):
        assert forbidden not in push_step["run"]
