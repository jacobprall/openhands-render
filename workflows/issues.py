"""The job format: one issue for the agent, as a plain JSON-serializable dict.

Workflow task arguments travel as JSON, so tasks pass dicts around and use
parse_issue to validate and fill defaults.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class Issue:
    repo: str  # owner/name on GitHub
    title: str
    task: str
    base: str = "main"
    verify: str = ""  # shell command run from workdir; empty skips verification
    workdir: str = "."
    id: str = ""  # stable id, used for the branch name; defaults to a slug of title
    private: bool = False  # clone on the host with GITHUB_TOKEN and copy it in

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.repo}.git"

    @property
    def branch(self) -> str:
        return f"openhands/{self.id}"

    def to_dict(self) -> dict:
        return asdict(self)


def slugify(text: str, max_length: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_length].rstrip("-") or "task"


def normalize_repo(repo: str) -> str:
    """Accept owner/name or a github.com URL; return owner/name."""
    repo = repo.strip()
    match = re.match(r"^(?:https://github\.com/|git@github\.com:)?(.+?)(?:\.git)?/?$", repo)
    candidate = match.group(1) if match else repo
    if not REPO_PATTERN.match(candidate):
        raise ValueError(f"repo must be owner/name or a github.com URL, got {repo!r}")
    return candidate


def parse_issue(data: dict) -> Issue:
    missing = [key for key in ("title", "task") if not data.get(key)]
    if missing:
        raise ValueError(f"issue is missing {', '.join(missing)}")
    from workflows.config import target_repo

    repo = (data.get("repo") or target_repo() or "").strip()
    if not repo:
        raise ValueError(
            "No target repo. Set 'repo' in the issue JSON (owner/name) or the "
            "TARGET_REPO environment variable. The example issues leave this blank "
            "on purpose so pull requests don't land on a repo you didn't choose."
        )
    workdir = (data.get("workdir") or ".").strip("/") or "."
    if workdir.startswith("..") or "/../" in f"/{workdir}/":
        raise ValueError(f"workdir must stay inside the repo, got {workdir!r}")
    known = {f for f in Issue.__dataclass_fields__}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"unknown issue fields: {', '.join(sorted(unknown))}")
    return Issue(
        repo=normalize_repo(repo),
        title=data["title"].strip(),
        task=data["task"],
        base=data.get("base") or "main",
        verify=data.get("verify") or "",
        workdir=workdir,
        id=slugify(data.get("id") or data["title"]),
        private=bool(data.get("private", False)),
    )
