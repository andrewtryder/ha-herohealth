#!/usr/bin/env python3
"""Determine, apply, and safely plan herohealth SDK dependency updates."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PYPI_URL = "https://pypi.org/pypi/herohealth/json"
CANONICAL_BRANCH = "deps/herohealth-sdk"
BRANCH_PREFIX = "deps/herohealth-"
MANAGED_PATHS = frozenset(
    {
        "custom_components/hero_health/manifest.json",
        "pyproject.toml",
        "uv.lock",
    }
)
SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
ALLOWED_COMMIT_PREFIXES = (
    "fix(deps): update herohealth to ",
    "build(deps): update herohealth to ",
)


@dataclass(frozen=True)
class VersionDecision:
    """Result of evaluating PyPI releases against the current SDK pin."""

    current: str
    target: str
    changed: bool


@dataclass(frozen=True)
class PrPlan:
    """Safe branch and PR action computed before touching git/GitHub."""

    # create | update | noop | skip_conflict | skip_manual_changes | skip_stale_base
    action: str
    branch: str
    title: str
    existing_pr: str
    remote_sha: str
    reason: str


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse a strict ``X.Y.Z`` semantic version tuple."""
    match = SEMVER_RE.fullmatch(version.strip())
    if not match:
        raise ValueError(f"Invalid stable semantic version: {version!r}")
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_valid_release_files(files: Any) -> bool:
    """Return True iff release files are non-empty, non-yanked, and installable."""
    if not isinstance(files, list) or not files:
        return False
    has_dist = False
    for entry in files:
        if not isinstance(entry, dict):
            return False
        if bool(entry.get("yanked", False)):
            return False
        if entry.get("packagetype") in {"bdist_wheel", "sdist"}:
            has_dist = True
    return has_dist


def read_current_version(root: Path = ROOT) -> str | None:
    """Read the current exact ``herohealth==X.Y.Z`` pin from manifest.json."""
    manifest_path = root / "custom_components" / "hero_health" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for req in manifest.get("requirements", []):
        if isinstance(req, str) and req.strip().startswith("herohealth=="):
            version = req.strip().split("==", 1)[1]
            parse_semver(version)
            return version
    return None


def fetch_pypi_metadata(url: str = PYPI_URL, timeout: float = 20.0) -> dict[str, Any]:
    """Fetch herohealth package metadata JSON from PyPI."""
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
        data = json.load(resp)
    if not isinstance(data, dict):
        raise ValueError("Unexpected PyPI JSON payload")
    return data


def select_target_version(
    current_version: str,
    pypi_data: dict[str, Any],
    requested_version: str = "",
) -> VersionDecision:
    """Select the highest valid, published, non-yanked stable SDK version."""
    current_tuple = parse_semver(current_version)
    releases = pypi_data.get("releases")
    if not isinstance(releases, dict):
        raise ValueError("PyPI metadata is missing 'releases'")

    requested = requested_version.strip()
    if requested:
        parse_semver(requested)
        if requested not in releases:
            raise ValueError(f"Requested version {requested} is not published on PyPI")
        files = releases[requested]
        if not is_valid_release_files(files):
            raise ValueError(
                f"Requested version {requested} is yanked or has no distribution files"
            )
        return VersionDecision(
            current=current_version,
            target=requested,
            changed=(requested != current_version),
        )

    valid_versions: list[str] = []
    for version, files in releases.items():
        if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
            continue
        if is_valid_release_files(files):
            valid_versions.append(version)

    if not valid_versions:
        raise ValueError(
            "No valid published non-yanked stable herohealth release found"
        )

    target = max(valid_versions, key=parse_semver)
    changed = parse_semver(target) > current_tuple
    if not changed:
        target = current_version
    return VersionDecision(current=current_version, target=target, changed=changed)


def update_pin_files(root: Path, target_version: str) -> None:
    """Update herohealth== pin consistently in manifest.json and pyproject.toml."""
    parse_semver(target_version)

    manifest_path = root / "custom_components" / "hero_health" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    requirements = manifest.get("requirements")
    if not isinstance(requirements, list):
        raise ValueError("manifest.json must declare a list of requirements")

    replaced = 0
    new_requirements: list[Any] = []
    for req in requirements:
        if isinstance(req, str) and req.strip().startswith("herohealth=="):
            new_requirements.append(f"herohealth=={target_version}")
            replaced += 1
        else:
            new_requirements.append(req)
    if replaced != 1:
        raise ValueError(
            f"Expected 1 herohealth== requirement in manifest.json, found {replaced}"
        )
    manifest["requirements"] = new_requirements
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    pyproject_path = root / "pyproject.toml"
    text = pyproject_path.read_text(encoding="utf-8")
    updated, count = re.subn(
        r'"herohealth==[0-9]+\.[0-9]+\.[0-9]+"',
        f'"herohealth=={target_version}"',
        text,
    )
    if count != 1:
        raise ValueError(f"Expected 1 herohealth pin in pyproject.toml, found {count}")
    pyproject_path.write_text(updated, encoding="utf-8")


def build_pr_title(target_version: str) -> str:
    """Return a Release-Please-compatible Conventional Commit patch PR title."""
    parse_semver(target_version)
    return f"fix(deps): update herohealth to {target_version}"


def build_pr_body(current_version: str, target_version: str) -> str:
    """Build the pull request description for an SDK dependency update."""
    return (
        f"Updates `herohealth` from `{current_version}` to `{target_version}`.\n\n"
        f"- Upstream release: https://github.com/andrewtryder/py-herohealth/releases/tag/v{target_version}\n"
        "- Upstream changelog: https://github.com/andrewtryder/py-herohealth/blob/main/CHANGELOG.md\n"
        f"- PyPI package: https://pypi.org/project/herohealth/{target_version}/\n\n"
        "Updated `custom_components/hero_health/manifest.json`, `pyproject.toml`, "
        "and `uv.lock` together and ran the full Home Assistant offline "
        "validation suite.\n\n"
        "Maintainer review and approval are required before merging and releasing.\n"
    )


def _is_bot_owned_commit(commit: dict[str, str]) -> bool:
    return (
        commit.get("author_name") == BOT_NAME
        and commit.get("author_email") == BOT_EMAIL
        and commit.get("committer_name") == BOT_NAME
        and commit.get("committer_email") == BOT_EMAIL
        and commit.get("subject", "").startswith(ALLOWED_COMMIT_PREFIXES)
    )


def evaluate_branch_safety(
    *,
    target_version: str,
    open_prs: list[dict[str, Any]],
    remote_branch_exists: bool,
    remote_sha: str | None,
    remote_has_common_ancestor: bool,
    remote_commits: list[dict[str, str]],
    remote_changed_files: set[str],
    files_identical_to_remote: bool,
    remote_based_on_base: bool,
    base_on_main: bool = True,
    main_changed_managed_files: bool = False,
) -> PrPlan:
    """Decide whether to create, update, no-op, or skip without overwriting work."""
    title = build_pr_title(target_version)

    if not base_on_main:
        raise ValueError(
            "Base commit is not an ancestor of origin/main; "
            "refusing to open dependency PR"
        )

    if main_changed_managed_files:
        return PrPlan(
            action="skip_stale_base",
            branch=CANONICAL_BRANCH,
            title=title,
            existing_pr="",
            remote_sha="",
            reason=(
                "main changed SDK-managed files since validation; rerun the workflow"
            ),
        )

    matching_prs = [
        pr
        for pr in open_prs
        if isinstance(pr.get("headRefName"), str)
        and (
            pr["headRefName"] == CANONICAL_BRANCH
            or pr["headRefName"].startswith(BRANCH_PREFIX)
        )
    ]

    non_canonical = [
        pr for pr in matching_prs if pr.get("headRefName") != CANONICAL_BRANCH
    ]
    if non_canonical:
        refs = ", ".join(
            f"#{pr.get('number')} ({pr.get('headRefName')})" for pr in non_canonical
        )
        return PrPlan(
            action="skip_conflict",
            branch=CANONICAL_BRANCH,
            title=title,
            existing_pr="",
            remote_sha="",
            reason=f"Conflicting open SDK dependency PR(s) exist: {refs}",
        )

    if len(matching_prs) > 1:
        refs = ", ".join(f"#{pr.get('number')}" for pr in matching_prs)
        return PrPlan(
            action="skip_conflict",
            branch=CANONICAL_BRANCH,
            title=title,
            existing_pr="",
            remote_sha="",
            reason=f"Multiple open PRs exist for {CANONICAL_BRANCH}: {refs}",
        )

    existing_pr_obj = matching_prs[0] if matching_prs else None
    existing_pr = str(existing_pr_obj["number"]) if existing_pr_obj else ""

    if not remote_branch_exists:
        return PrPlan(
            action="create",
            branch=CANONICAL_BRANCH,
            title=title,
            existing_pr=existing_pr,
            remote_sha="",
            reason=f"Creating {CANONICAL_BRANCH} for herohealth=={target_version}",
        )

    if not remote_sha:
        raise ValueError("remote_sha must be provided when remote_branch_exists=True")

    if not remote_has_common_ancestor:
        return PrPlan(
            action="skip_manual_changes",
            branch=CANONICAL_BRANCH,
            title=title,
            existing_pr=existing_pr,
            remote_sha=remote_sha,
            reason=(
                f"Remote branch {CANONICAL_BRANCH} does not share history with main; "
                "refusing to overwrite"
            ),
        )

    if not all(_is_bot_owned_commit(commit) for commit in remote_commits):
        return PrPlan(
            action="skip_manual_changes",
            branch=CANONICAL_BRANCH,
            title=title,
            existing_pr=existing_pr,
            remote_sha=remote_sha,
            reason=(
                f"Remote branch {CANONICAL_BRANCH} contains non-bot or manual commits; "
                "refusing to overwrite"
            ),
        )

    unexpected_files = sorted(remote_changed_files - MANAGED_PATHS)
    if unexpected_files:
        return PrPlan(
            action="skip_manual_changes",
            branch=CANONICAL_BRANCH,
            title=title,
            existing_pr=existing_pr,
            remote_sha=remote_sha,
            reason=(
                f"Remote branch {CANONICAL_BRANCH} modifies unmanaged file(s): "
                + ", ".join(unexpected_files)
            ),
        )

    if (
        files_identical_to_remote
        and remote_based_on_base
        and existing_pr_obj is not None
        and existing_pr_obj.get("title") == title
    ):
        return PrPlan(
            action="noop",
            branch=CANONICAL_BRANCH,
            title=title,
            existing_pr=existing_pr,
            remote_sha=remote_sha,
            reason=f"Open PR #{existing_pr} is already up to date for {target_version}",
        )

    return PrPlan(
        action="update",
        branch=CANONICAL_BRANCH,
        title=title,
        existing_pr=existing_pr,
        remote_sha=remote_sha,
        reason=(
            f"Updating bot-owned {CANONICAL_BRANCH} for herohealth=={target_version}"
        ),
    )


def _write_github_output(values: dict[str, str]) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        return
    with Path(output_path).open("a", encoding="utf-8") as fh:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise ValueError(f"Multiline GITHUB_OUTPUT value not allowed: {key}")
            fh.write(f"{key}={value}\n")


def _run_git(
    root: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=check,
        capture_output=True,
        text=True,
    )


def inspect_git_and_plan_pr(
    root: Path,
    *,
    current_version: str,
    target_version: str,
    base_sha: str,
    open_prs: list[dict[str, Any]],
    main_ref: str = "refs/remotes/origin/main",
) -> PrPlan:
    """Inspect local git refs for origin/deps/herohealth-sdk and plan safely."""
    main_rev = _run_git(root, "rev-parse", "--verify", "--quiet", main_ref, check=False)
    if main_rev.returncode != 0:
        raise ValueError(f"Main reference {main_ref!r} could not be resolved")

    ancestor_proc = _run_git(
        root, "merge-base", "--is-ancestor", base_sha, main_ref, check=False
    )
    base_on_main = ancestor_proc.returncode == 0
    if not base_on_main:
        raise ValueError(
            f"Base commit {base_sha} is not an ancestor of {main_ref}; "
            "refusing to open dependency PR"
        )

    main_diff_proc = _run_git(
        root,
        "diff",
        "--quiet",
        base_sha,
        main_ref,
        "--",
        *sorted(MANAGED_PATHS),
        check=False,
    )
    if main_diff_proc.returncode not in (0, 1):
        raise ValueError(
            f"Failed to compare {base_sha} against {main_ref}: "
            f"{main_diff_proc.stderr.strip()}"
        )
    main_changed_managed_files = main_diff_proc.returncode == 1

    remote_ref = f"refs/remotes/origin/{CANONICAL_BRANCH}"
    rev_proc = _run_git(
        root, "rev-parse", "--verify", "--quiet", remote_ref, check=False
    )
    remote_branch_exists = rev_proc.returncode == 0
    remote_sha = rev_proc.stdout.strip() if remote_branch_exists else None

    remote_has_common_ancestor = False
    remote_based_on_base = False
    remote_commits: list[dict[str, str]] = []
    remote_changed_files: set[str] = set()
    files_identical_to_remote = False

    if remote_branch_exists and remote_sha:
        mb_proc = _run_git(root, "merge-base", base_sha, remote_sha, check=False)
        if mb_proc.returncode == 0:
            merge_base = mb_proc.stdout.strip()
            remote_has_common_ancestor = True
            remote_based_on_base = merge_base == base_sha

            log_proc = _run_git(
                root,
                "log",
                "--format=%an%x00%ae%x00%cn%x00%ce%x00%s",
                f"{merge_base}..{remote_sha}",
            )
            for line in log_proc.stdout.splitlines():
                if not line:
                    continue
                an, ae, cn, ce, subject = line.split("\x00", 4)
                remote_commits.append(
                    {
                        "author_name": an,
                        "author_email": ae,
                        "committer_name": cn,
                        "committer_email": ce,
                        "subject": subject,
                    }
                )

            files_proc = _run_git(
                root,
                "diff",
                "--name-only",
                merge_base,
                remote_sha,
            )
            remote_changed_files = {
                line.strip() for line in files_proc.stdout.splitlines() if line.strip()
            }

            diff_proc = _run_git(
                root,
                "diff",
                "--quiet",
                remote_sha,
                "--",
                *sorted(MANAGED_PATHS),
                check=False,
            )
            files_identical_to_remote = diff_proc.returncode == 0

    return evaluate_branch_safety(
        target_version=target_version,
        open_prs=open_prs,
        remote_branch_exists=remote_branch_exists,
        remote_sha=remote_sha,
        remote_has_common_ancestor=remote_has_common_ancestor,
        remote_commits=remote_commits,
        remote_changed_files=remote_changed_files,
        files_identical_to_remote=files_identical_to_remote,
        remote_based_on_base=remote_based_on_base,
        base_on_main=base_on_main,
        main_changed_managed_files=main_changed_managed_files,
    )


def _cmd_check(args: argparse.Namespace) -> int:
    root = Path(args.root)
    current = read_current_version(root)
    if current is None:
        print("manifest.json does not declare a herohealth== pin yet; skipping update.")
        _write_github_output({"changed": "false"})
        return 0

    pypi_data = fetch_pypi_metadata()
    decision = select_target_version(
        current,
        pypi_data,
        requested_version=os.environ.get("REQUESTED_VERSION", args.requested_version),
    )
    _write_github_output(
        {
            "current": decision.current,
            "target": decision.target,
            "changed": "true" if decision.changed else "false",
        }
    )
    print(
        f"current={decision.current} target={decision.target} "
        f"changed={decision.changed}"
    )
    return 0


def _cmd_apply(args: argparse.Namespace) -> int:
    update_pin_files(Path(args.root), args.version)
    print(f"Updated manifest.json and pyproject.toml to herohealth=={args.version}")
    return 0


def _cmd_plan_pr(args: argparse.Namespace) -> int:
    open_prs = json.loads(Path(args.open_prs_file).read_text(encoding="utf-8"))
    if not isinstance(open_prs, list):
        raise ValueError("open-prs-file must contain a JSON array")

    plan = inspect_git_and_plan_pr(
        Path(args.root),
        current_version=args.current_version,
        target_version=args.target_version,
        base_sha=args.base_sha,
        open_prs=open_prs,
    )

    body_path = Path(args.body_file)
    body_path.write_text(
        build_pr_body(args.current_version, args.target_version),
        encoding="utf-8",
    )

    _write_github_output(
        {
            "action": plan.action,
            "branch": plan.branch,
            "title": plan.title,
            "existing_pr": plan.existing_pr,
            "remote_sha": plan.remote_sha,
            "reason": plan.reason,
        }
    )
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as fh:
            fh.write(
                f"### SDK Update PR Plan\n"
                f"- Action: `{plan.action}`\n"
                f"- Branch: `{plan.branch}`\n"
                f"- Title: `{plan.title}`\n"
                f"- Reason: {plan.reason}\n"
            )
    print(f"action={plan.action} branch={plan.branch} reason={plan.reason}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT), help="Repository root path")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser("check", help="Check PyPI for newer SDK")
    check_parser.add_argument("--requested-version", default="")
    check_parser.set_defaults(func=_cmd_check)

    apply_parser = subparsers.add_parser("apply", help="Update SDK version pins")
    apply_parser.add_argument("--version", required=True)
    apply_parser.set_defaults(func=_cmd_apply)

    plan_parser = subparsers.add_parser("plan-pr", help="Plan safe PR update")
    plan_parser.add_argument("--current-version", required=True)
    plan_parser.add_argument("--target-version", required=True)
    plan_parser.add_argument("--base-sha", required=True)
    plan_parser.add_argument("--open-prs-file", required=True)
    plan_parser.add_argument("--body-file", required=True)
    plan_parser.set_defaults(func=_cmd_plan_pr)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
