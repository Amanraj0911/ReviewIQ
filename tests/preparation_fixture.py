"""Synthetic Git objects and REST responses. No provider connection is allowed."""
from copy import deepcopy

import httpx

from reviewiq.preparation import PreparationService
from test_evidence_policy_integration import BASE_FILES, HEAD_FILES, PATCHES, CRITERIA
from test_incremental import github_fixture
from test_review_context import BASE, HEAD

TIP = "c"*40
REPO = "fictional/sample"
URL = "/api/reviews/prepare"
SETTINGS = dict(GITHUB_REPO=REPO, GITHUB_TOKEN="synthetic-private", JIRA_SITE="fictional.atlassian.net",
                JIRA_EMAIL="fixture@example.invalid", JIRA_TOKEN="synthetic-private", JIRA_CRITERIA_FIELD="",
                REVIEWIQ_MAX_ATTEMPTS="1", REVIEWIQ_CHUNK_MAX="512", REVIEWIQ_CHUNK_TARGET="384",
                REVIEWIQ_CHUNK_OVERLAP="64", REVIEWIQ_EMBED_BATCH="8")


def objects(sha, sources):
    result = github_fixture({p: text.encode() for p, text in sources.items()})
    commit = result.pop("git/commits/" + BASE)
    result["git/commits/" + sha] = dict(commit, sha=sha)
    return result


class Remote:
    def __init__(self):
        self.calls = []
        self.repo = dict(id=72, full_name=REPO)
        self.meta = dict(number=7, title="PAY-7 Update retry", changed_files=2,
                         base=dict(repo=self.repo.copy(), ref="main", sha=TIP),
                         head=dict(repo=self.repo.copy(), ref="fix", sha=HEAD))
        self.compare = dict(base_commit=dict(sha=TIP), merge_base_commit=dict(sha=BASE),
                            commits=[dict(sha=HEAD)], total_commits=1)
        self.changes = [dict(filename=path, status="modified", patch=patch, additions=1, deletions=1)
                        for path, patch in PATCHES.items()]
        self.ticket = dict(key="PAY-7", fields=dict(summary="Synthetic order",
                           description="private description\nAcceptance criteria:\n" + "\n".join(CRITERIA)))
        self.resources = objects(BASE, BASE_FILES) | objects(HEAD, HEAD_FILES)
        self.resources.update({"pulls/7": self.meta, "pulls/7/files": self.changes,
                               f"compare/{TIP}...{HEAD}": self.compare, "issue": self.ticket})
        self.move_at = None

    def respond(self, request):
        assert request.method == "GET"
        if request.url.host == SETTINGS["JIRA_SITE"]:
            assert request.url.path == "/rest/api/3/issue/PAY-7"
            key = "issue"
        else:
            assert request.url.host == "api.github.com"
            prefix = "/repos/" + REPO
            assert request.url.path.startswith(prefix)
            key = request.url.path[len(prefix):].lstrip("/")
        self.calls.append(key)
        data = deepcopy(self.resources[key])
        if key == "pulls/7" and self.calls.count(key) == self.move_at:
            data["head"]["sha"] = "e"*40
        if isinstance(data, int):
            return httpx.Response(data, text="synthetic-private")
        return httpx.Response(200, json=data)

    def service(self):
        def client(**kwargs):
            return httpx.Client(transport=httpx.MockTransport(self.respond), **kwargs)
        return PreparationService(client_factory=client)
