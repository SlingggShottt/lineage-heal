"""NFR-SEC-01: the CI secret scan fails whenever it cannot show the new commits are clean.

The job's own shell scripts are read from `ci.yml` and run with stand-ins for `curl` and
gitleaks, so nothing is downloaded. What the real binary does with a planted token was checked by
hand when the job was written (LH-081).
"""

import hashlib
import io
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[2]
WORKFLOW: dict[str, Any] = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
JOB: dict[str, Any] = WORKFLOW["jobs"]["secrets"]
BASE = "a" * 40
HEAD = "b" * 40

# What gitleaks 8.30.0 printed, with exit status 0, for a commit range git did not know.
GIT_FAILED = """\
2:01PM ERR [git] fatal: Invalid revision range aaaa..bbbb
2:01PM ERR error="stderr is not empty"
2:01PM INF 0 commits scanned.
2:01PM INF no leaks found"""


def step(name: str) -> dict[str, Any]:
    (found,) = [item for item in JOB["steps"] if item.get("name") == name]
    return found


def run_step(name: str, folder: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run a step's script the way a GitHub runner would, with `folder/bin` first on the PATH."""
    # GitHub adds pipefail only when the step names `shell: bash`.
    named_bash = step(name).get("shell") == "bash"
    flags = ["--noprofile", "--norc", "-eo", "pipefail"] if named_bash else ["-e"]
    script = folder / "step.sh"
    script.write_text(step(name)["run"])
    return subprocess.run(  # noqa: S603 - the script is the repository's own workflow step
        ["bash", *flags, str(script)],  # noqa: S607
        cwd=folder,
        env={"PATH": f"{folder / 'bin'}:/usr/bin:/bin", "RUNNER_TEMP": str(folder), **env},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def stand_in(path: Path, body: str) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


# --- the scan ------------------------------------------------------------------------------


def scan(
    folder: Path,
    *,
    output: str = "2:01PM INF no leaks found",
    status: int = 0,
    base: str = BASE,
    head: str = HEAD,
) -> subprocess.CompletedProcess[str]:
    (folder / "output.txt").write_text(f"{output}\n")
    stand_in(
        folder / "gitleaks",
        f'printf "%s\\n" "$@" > "{folder}/arguments.txt"\ncat "{folder}/output.txt"\nexit {status}',
    )
    return run_step("Scan the new commits", folder, {"BASE_SHA": base, "HEAD_SHA": head})


def test_a_clean_scan_passes_after_reading_the_new_commits_with_secrets_hidden(
    tmp_path: Path,
) -> None:
    result = scan(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    arguments = (tmp_path / "arguments.txt").read_text().splitlines()
    assert arguments[0] == "git"
    # the repository's logs are public
    assert "--redact" in arguments
    # without --diff-merges, a secret added by a merge commit is not read
    assert f"--log-opts=--diff-merges=first-parent {BASE}..{HEAD}" in arguments


def test_a_found_secret_fails_the_job(tmp_path: Path) -> None:
    """The output goes through `tee`, which would otherwise decide the exit status."""
    result = scan(tmp_path, output="2:01PM WRN leaks found: 1", status=1)

    assert result.returncode != 0


def test_a_git_error_fails_the_job_although_gitleaks_reports_success(tmp_path: Path) -> None:
    result = scan(tmp_path, output=GIT_FAILED, status=0)

    assert result.returncode != 0
    assert "::error::" in result.stdout


@pytest.mark.parametrize(("base", "head"), [("", HEAD), (BASE, ""), ("", "")])
def test_a_missing_end_of_the_range_fails_before_anything_is_scanned(
    tmp_path: Path, base: str, head: str
) -> None:
    """`..<head>` and `<base>..` are valid to git and can hold no commits at all."""
    result = scan(tmp_path, base=base, head=head)

    assert result.returncode != 0
    assert not (tmp_path / "arguments.txt").exists()


def test_the_range_covers_a_pull_requests_commits_or_the_commits_a_push_added() -> None:
    env = step("Scan the new commits")["env"]

    assert env == {
        "BASE_SHA": "${{ github.event.pull_request.base.sha || github.event.before }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha || github.sha }}",
    }


def test_the_whole_history_is_checked_out() -> None:
    """The default checkout holds one commit, so there would be no range to read."""
    (checkout,) = [
        item for item in JOB["steps"] if item.get("uses", "").startswith("actions/checkout@")
    ]

    assert checkout["with"]["fetch-depth"] == 0


# --- the pinned binary ---------------------------------------------------------------------


def test_ci_and_the_pre_commit_hook_run_the_same_gitleaks() -> None:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    (hook,) = [repo for repo in config["repos"] if repo["repo"].endswith("/gitleaks/gitleaks")]

    assert hook["rev"] == f"v{JOB['env']['GITLEAKS_VERSION']}"


def install(folder: Path, *, checksum_matches: bool = False) -> subprocess.CompletedProcess[str]:
    """Run the install step with a `curl` that delivers a small archive holding `gitleaks`."""
    served = folder / "served.tar.gz"
    content = b"not the released binary\n"
    with tarfile.open(served, "w:gz") as archive:
        member = tarfile.TarInfo("gitleaks")
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    stand_in(
        folder / "bin" / "curl",
        f'printf "%s\\n" "$@" > "{folder}/arguments.txt"\n'
        'while [ "$#" -gt 0 ]; do\n'
        f'  if [ "$1" = "--output" ]; then cp "{served}" "$2"; fi\n'
        "  shift\n"
        "done",
    )
    env = dict(JOB["env"])
    if checksum_matches:
        env["GITLEAKS_SHA256"] = hashlib.sha256(served.read_bytes()).hexdigest()
    return run_step("Install gitleaks", folder, env)


def test_a_download_that_does_not_match_the_checksum_is_never_unpacked(tmp_path: Path) -> None:
    result = install(tmp_path)

    assert result.returncode != 0
    assert not (tmp_path / "gitleaks").exists()


def test_a_download_that_matches_is_unpacked_from_the_pinned_release(tmp_path: Path) -> None:
    result = install(tmp_path, checksum_matches=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "gitleaks").exists()
    version = JOB["env"]["GITLEAKS_VERSION"]
    assert (
        "https://github.com/gitleaks/gitleaks/releases/download/"
        f"v{version}/gitleaks_{version}_linux_x64.tar.gz"
    ) in (tmp_path / "arguments.txt").read_text().splitlines()
