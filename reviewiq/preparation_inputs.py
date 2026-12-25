"""Bounded, same-repository PR import for persistent review preparation."""
from dataclasses import dataclass
import json
import re

from .connectors import configured, github_get, issue_key, jira_issue, patch_files, RepositoryMismatch
from .domain import PullRequest, parse_patch
from .embed_snapshot import unique_fields
from .knowledge import git_path


class RevisionConflict(ValueError):
    """The provider did not return a stable, verifiable pair of revisions."""


@dataclass(frozen=True)
class RevisionPin:
    repository_id: int
    number: int
    target_tip: str
    head: str
    target: str
    branch: str
    title: str
    changed_files: int


@dataclass(frozen=True)
class ReviewInputs:
    pin: RevisionPin
    pr: PullRequest
    previous_paths: dict


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-fA-F]{40}", value):
        raise RevisionConflict()
    return value.lower()


def _get(client, repo, path, *, limit=524288, **params):
    response = github_get(client, repo, path, max_bytes=limit, **params)
    if response.status_code != 200 or "content-range" in response.headers or "link" in response.headers:
        raise ValueError("Incomplete provider response.")
    return json.loads(response.content, object_pairs_hook=unique_fields)


def _pin(client, repo, number):
    meta = _get(client, repo, f"pulls/{number}")
    base, head = meta["base"], meta["head"]
    identity = base["repo"]["id"]
    if type(identity) is not int or not 0 < identity < 2**63:
        raise RepositoryMismatch()
    for side in (base, head):
        info = side.get("repo") or {}
        if (type(info.get("id")) is not int or info["id"] != identity
                or info.get("full_name", "").casefold() != repo.casefold()):
            raise RepositoryMismatch()
    if type(meta["number"]) is not int or meta["number"] != number:
        raise RevisionConflict()
    if type(meta["changed_files"]) is not int or not 1 <= meta["changed_files"] <= 40:
        raise ValueError("Unsupported PR size.")
    return RevisionPin(identity, number, _sha(base["sha"]), _sha(head["sha"]),
                       base["ref"], head["ref"], meta["title"], meta["changed_files"])


def confirm(client, repo, pin):
    if _pin(client, repo, pin.number) != pin:
        raise RevisionConflict()


def fetch(client, number, *, expected_repository_id=None):
    repo = configured()["repo"]
    if (not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
            or any(part in (".", "..") for part in repo.split("/"))):
        raise ValueError("Invalid configured repository.")
    pin = _pin(client, repo, number)
    if expected_repository_id is not None and pin.repository_id != expected_repository_id:
        raise RepositoryMismatch()
    comparison = _get(client, repo, f"compare/{pin.target_tip}...{pin.head}", limit=6*1024**2)
    base = _sha(comparison["merge_base_commit"]["sha"])
    commits = comparison["commits"]
    if (pin.target_tip == pin.head or base == pin.head
            or _sha(comparison["base_commit"]["sha"]) != pin.target_tip
            or not commits or len(commits) != comparison["total_commits"]
            or _sha(commits[-1]["sha"]) != pin.head):
        raise RevisionConflict()
    ticket = jira_issue(client, issue_key(pin.title, pin.branch), verify_key=True)
    changes = _get(client, repo, f"pulls/{number}/files", limit=2*1024**2, per_page=100)
    files = patch_files(changes, pin.changed_files)
    previous = {}
    for change in changes:
        path = git_path(change["filename"])
        if change["status"] == "renamed":
            previous[path] = git_path(change["previous_filename"])
        elif change["status"] not in ("modified", "added", "removed"):
            raise ValueError("Unsupported change.")
    pr = PullRequest(repo=repo, repository_id=pin.repository_id, number=number, title=pin.title,
                     branch=pin.branch, target=pin.target, base=base, head=pin.head, files=files, **ticket)
    for patch in pr.files:
        parse_patch(patch)
    confirm(client, repo, pin)
    return ReviewInputs(pin, pr, previous)
