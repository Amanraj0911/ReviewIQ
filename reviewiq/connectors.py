"""Read-only adapters. Network destinations are controlled by local configuration."""
import base64
import os
import re
from pathlib import PurePosixPath


from .domain import PullRequest
from .index import terms
from .store import cached_blob


def configured():
    def has(*keys):
        return all(os.getenv(k, "").strip() for k in keys)
    return dict(github=has("GITHUB_REPO"), repo=os.getenv("GITHUB_REPO",""),
                jira=has("JIRA_SITE","JIRA_EMAIL","JIRA_TOKEN"),
                gemini=has("GEMINI_API_KEY","GEMINI_MODEL"),
                embeddings=has("EMBEDDING_MODEL_DIR"))


def plain(node):
    """Preserve paragraph and list boundaries in Jira's Atlassian Document Format."""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "hardBreak":
        return "\n"
    text = node.get("text","") + "".join(plain(c) for c in node.get("content", []))
    return text + ("\n" if kind in ("paragraph","heading","listItem") else "")


def jira_issue(client, key):
    site = os.environ["JIRA_SITE"]
    if not re.fullmatch(r"[a-zA-Z0-9-]+\.atlassian\.net", site):
        raise ValueError("JIRA_SITE should look like example.atlassian.net.")
    field = os.getenv("JIRA_CRITERIA_FIELD", "")
    if field and not re.fullmatch(r"customfield_\d+", field):
        raise ValueError("Invalid Jira criteria field.")
    response = client.get(f"https://{site}/rest/api/3/issue/{key}",
                          auth=(os.environ["JIRA_EMAIL"], os.environ["JIRA_TOKEN"]),
                          params={"fields":"summary,description"+(","+field if field else "")})
    fields = response.raise_for_status().json()["fields"]
    desc = plain(fields.get("description")).strip()
    body = plain(fields.get(field)) if field else ""
    if not body.strip():
        match = re.search(r"(?im)^\s*acceptance criteria\s*:?\s*", desc)
        body = desc[match.end():] if match else ""
    items = [x.strip(" \t-*•") for x in body.splitlines() if x.strip(" \t-*•")]
    warnings = []
    if not items:
        items = [fields["summary"]]
        warnings.append("No separate acceptance criteria found. Only the Jira summary is scored.")
    return dict(key=key, summary=fields["summary"], description=desc, criteria=items, limitations=warnings)


def snapshot(get, repo, sha, query, warnings):
    tree = get("git/trees/"+sha, recursive=1)
    words = set(terms(query))
    candidates = []
    for node in tree["tree"]:
        path = PurePosixPath(node["path"])
        if node.get("mode") not in ("100644","100755") or node.get("size", 0) > 60000:
            continue
        if path.suffix.lower() not in {".cs",".ts",".tsx",".js",".py",".go",".java",".sql",".vb",".rs"}:
            continue
        if any(part.startswith(".") or part in {"vendor","node_modules","obj","bin","dist","build"}
               for part in path.parts):
            continue
        candidates.append(node)
    candidates.sort(key=lambda f: (-len(words.intersection(terms(f["path"]))), f["path"]))
    if tree.get("truncated"):
        warnings.append("GitHub returned a truncated proposed tree. Some paths were unavailable.")
    sources = {}
    for node in candidates[:30]:
        blob = node["sha"]
        def load():
            data = get("git/blobs/"+blob)
            return base64.b64decode(data["content"]).decode("utf8",errors="replace")
        sources[node["path"]] = cached_blob(repo+":"+blob, load)
    warnings.append(f"Partial proposed-code context includes {len(sources)} of {len(candidates)} visible eligible files "
                    "(up to 30 files of 60 KB each, ranked by path).")
    return sources


class RepositoryMismatch(ValueError):
    """A saved GitHub review belongs to a different repository."""


def github_pr(client, number, use_context=True, *, expected_repository_id=None):
    settings = configured()
    repo = settings["repo"]
    if not settings["jira"] or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or ".." in repo.split("/"):
        raise ValueError("Configure GITHUB_REPO and Jira Cloud in .env, then restart.")
    headers = {"Accept":"application/vnd.github+json"}
    if token := os.getenv("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer "+token

    def get(endpoint, **params):
        return client.get(f"https://api.github.com/repos/{repo}/{endpoint}",
                          headers=headers, params=params).raise_for_status().json()

    endpoint = f"pulls/{number}"
    meta = get(endpoint)
    repository_id = meta["base"]["repo"]["id"]
    if expected_repository_id is not None and repository_id != expected_repository_id:
        raise RepositoryMismatch("GitHub repository identity differs from the saved review.")
    if meta["changed_files"] > 40:
        raise ValueError("This local build accepts at most 40 changed files.")
    title, branch = meta["title"], meta["head"]["ref"]
    keys = set(re.findall(r"(?<![A-Z0-9])([A-Z][A-Z0-9_]*-\d+)\b", title+" "+branch))
    if len(keys) != 1:
        raise ValueError("Use exactly one Jira key in the PR title or branch.")
    ticket = jira_issue(client, keys.pop())
    changes = get(endpoint+"/files", per_page=100)
    if len(changes) != meta["changed_files"] or any(not f.get("patch") for f in changes):
        raise ValueError("Incomplete, binary or patchless PR. Review a smaller text diff.")
    files = [dict(path=f["filename"], patch=f["patch"]) for f in changes]
    for f in changes:
        lines = f["patch"].splitlines()
        if any(sum(s.startswith(prefix) for s in lines) != f[count]
               for prefix, count in (("+","additions"),("-","deletions"))):
            raise ValueError("GitHub omitted part of the diff.")
    check = get(endpoint)
    if any(check[k]["sha"] != meta[k]["sha"] for k in ("base","head")):
        raise ValueError("The PR changed during import. Run the review again.")
    base = meta["base"]["sha"]
    head = meta["head"]["sha"]
    sources = snapshot(get, repo, head, title+" "+" ".join(f["path"] for f in files),
                       ticket["limitations"]) if use_context else {}
    return PullRequest(repo=repo, repository_id=repository_id, number=number, title=title, branch=branch,
                       target=meta["base"]["ref"], base=base, head=head,
                       files=files, sources=sources, **ticket)


def generate(client, prompt):
    model = os.getenv("GEMINI_MODEL", "")
    if not re.fullmatch(r"[\w.-]+", model) or not configured()["gemini"]:
        raise ValueError("Configure GEMINI_MODEL and GEMINI_API_KEY in .env first.")
    response = client.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                           headers={"x-goog-api-key":os.environ["GEMINI_API_KEY"]},
                           json={"contents":[{"parts":[{"text":prompt}]}],
                                 "generationConfig":{"responseMimeType":"application/json"}})
    result = response.raise_for_status().json()
    return result["candidates"][0]["content"]["parts"][0]["text"]
