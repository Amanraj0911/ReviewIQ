"""Read-only adapters. Network destinations are controlled by local configuration."""
import base64
from contextvars import ContextVar
from dataclasses import replace
import os
import re
from pathlib import PurePosixPath


from .resilience import RetryPolicy, request
from .domain import PullRequest
from .index import terms
from .store import cached_blob

single_generation_attempt = ContextVar("single_generation_attempt", default=False)


def diagnostics_enabled():
    return os.getenv("REVIEWIQ_DIAGNOSTICS", "").strip() == "1"


def configured():
    def has(*keys):
        return all(os.getenv(k, "").strip() for k in keys)
    return dict(github=has("GITHUB_REPO"), repo=os.getenv("GITHUB_REPO",""),
                jira=has("JIRA_SITE","JIRA_EMAIL","JIRA_TOKEN"),
                gemini=has("GEMINI_API_KEY","GEMINI_MODEL"),
                embeddings=has("EMBEDDING_MODEL_DIR"), diagnostics=diagnostics_enabled())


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


def jira_issue(client, key, *, verify_key=False):
    site = os.environ["JIRA_SITE"]
    if not re.fullmatch(r"[a-zA-Z0-9-]+\.atlassian\.net", site):
        raise ValueError("JIRA_SITE should look like example.atlassian.net.")
    field = os.getenv("JIRA_CRITERIA_FIELD", "")
    if field and not re.fullmatch(r"customfield_\d+", field):
        raise ValueError("Invalid Jira criteria field.")
    response = request(client,"Jira","GET",f"https://{site}/rest/api/3/issue/{key}",
                          auth=(os.environ["JIRA_EMAIL"], os.environ["JIRA_TOKEN"]),
                          params={"fields":"summary,description"+(","+field if field else "")})
    issue = response.raise_for_status().json()
    if verify_key and issue.get("key") != key:
        raise ValueError("Jira issue identity mismatch.")
    fields = issue["fields"]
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


SOURCE_EXTENSIONS = {".cs",".ts",".tsx",".js",".py",".go",".java",".sql",".vb",".rs"}
IGNORED_DIRECTORIES = {"vendor","node_modules","obj","bin","dist","build"}


def snapshot(get, repo, sha, query, warnings, *, changed_paths):
    tree = get("git/trees/"+sha, recursive=1)
    words = set(terms(query))
    candidates = []
    for node in tree["tree"]:
        path = PurePosixPath(node["path"])
        if node.get("mode") not in ("100644","100755") or node.get("size", 0) > 60000:
            continue
        if path.suffix.lower() not in SOURCE_EXTENSIONS:
            continue
        if any(part.startswith(".") or part in IGNORED_DIRECTORIES
               for part in path.parts):
            continue
        candidates.append(node)
    candidates.sort(key=lambda f: (f["path"] not in changed_paths,
                                   -len(words.intersection(terms(f["path"]))), f["path"]))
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
                    "(up to 30 files of 60 KB each, changed paths first).")
    return sources


class RepositoryMismatch(ValueError):
    """A saved GitHub review belongs to a different repository."""


def github_get(client, repo, endpoint="", *, max_bytes=None, **params):
    headers = {"Accept":"application/vnd.github+json"}
    if token := os.getenv("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer "+token
    url = f"https://api.github.com/repos/{repo}"
    if endpoint:
        url += "/" + endpoint
    return request(client, "GitHub", "GET", url, headers=headers, params=params, max_bytes=max_bytes)


def issue_key(title, branch):
    keys = set(re.findall(r"(?<![A-Z0-9])([A-Z][A-Z0-9_]*-\d+)\b", title+" "+branch))
    if len(keys) != 1:
        raise ValueError("Use exactly one Jira key in the PR title or branch.")
    return keys.pop()


def patch_files(changes, expected):
    if len(changes) != expected or any(not f.get("patch") for f in changes):
        raise ValueError("Incomplete, binary or patchless PR. Review a smaller text diff.")
    for f in changes:
        lines = f["patch"].splitlines()
        if any(sum(s.startswith(prefix) for s in lines) != f[count]
               for prefix, count in (("+","additions"),("-","deletions"))):
            raise ValueError("GitHub omitted part of the diff.")
    return [dict(path=f["filename"], patch=f["patch"]) for f in changes]


def github_pr(client, number, use_context=True, *, expected_repository_id=None):
    settings = configured()
    repo = settings["repo"]
    if not settings["jira"] or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or ".." in repo.split("/"):
        raise ValueError("Configure GITHUB_REPO and Jira Cloud in .env, then restart.")
    def get(endpoint, **params):
        return github_get(client, repo, endpoint, **params).raise_for_status().json()

    endpoint = f"pulls/{number}"
    meta = get(endpoint)
    repository_id = meta["base"]["repo"]["id"]
    if expected_repository_id is not None and repository_id != expected_repository_id:
        raise RepositoryMismatch("GitHub repository identity differs from the saved review.")
    if meta["changed_files"] > 40:
        raise ValueError("This local build accepts at most 40 changed files.")
    title, branch = meta["title"], meta["head"]["ref"]
    ticket = jira_issue(client, issue_key(title, branch))
    changes = get(endpoint+"/files", per_page=100)
    files = patch_files(changes, meta["changed_files"])
    check = get(endpoint)
    if any(check[k]["sha"] != meta[k]["sha"] for k in ("base","head")):
        raise ValueError("The PR changed during import. Run the review again.")
    base = meta["base"]["sha"]
    head = meta["head"]["sha"]
    sources = snapshot(get, repo, head, title+" "+" ".join(f["path"] for f in files),
                       ticket["limitations"], changed_paths={f["path"] for f in files}) if use_context else {}
    return PullRequest(repo=repo, repository_id=repository_id, number=number, title=title, branch=branch,
                       target=meta["base"]["ref"], base=base, head=head,
                       files=files, sources=sources, **ticket)


FINISH_REASONS = {
    "FINISH_REASON_UNSPECIFIED", "STOP", "MAX_TOKENS", "SAFETY", "RECITATION",
    "LANGUAGE", "OTHER", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII",
    "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "TOO_MANY_TOOL_CALLS",
    "IMAGE_SAFETY", "IMAGE_PROHIBITED_CONTENT", "IMAGE_OTHER", "NO_IMAGE", "IMAGE_RECITATION",
}
TOKEN_FIELDS = ("promptTokenCount", "candidatesTokenCount", "totalTokenCount",
                "cachedContentTokenCount", "thoughtsTokenCount", "toolUsePromptTokenCount")


def generation_metadata(model, candidate, usage):
    # Only the configured model ID and known scalar fields can leave the adapter.
    finish = candidate.get("finishReason")
    counts = {}
    if isinstance(usage, dict):
        for field in TOKEN_FIELDS:
            value = usage.get(field)
            if type(value) is int and 0 <= value <= 2**31 - 1:
                counts[field] = value
    return dict(model=model if re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", model) else None,
                finish_reason=finish if isinstance(finish, str) and finish in FINISH_REASONS else None,
                token_usage=counts)


class GeminiRequestError(Exception):
    """Safe message for a rejected structured generation request."""


def generation_body(prompt, schema, max_output_tokens):
    if not schema:
        raise GeminiRequestError("A response schema is required for Gemini reviews.")
    config = {"responseMimeType":"application/json", "responseJsonSchema":schema}
    if max_output_tokens is not None:
        config["maxOutputTokens"] = max_output_tokens
    return {"contents":[{"parts":[{"text":prompt}]}], "generationConfig":config}


def generate(client, prompt, *, schema, metadata=None, max_output_tokens=None, budget=None, on_failure=None,
             strict_response=False):
    model = os.getenv("GEMINI_MODEL", "")
    if not re.fullmatch(r"[\w.-]+", model) or not configured()["gemini"]:
        raise ValueError("Configure GEMINI_MODEL and GEMINI_API_KEY in .env first.")
    policy = replace(RetryPolicy.configured(), attempts=1) if single_generation_attempt.get() else None
    response = request(client,"Gemini","POST",f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                           policy=policy,
                           metadata=metadata,budget=budget,on_failure=on_failure,headers={"x-goog-api-key":os.environ["GEMINI_API_KEY"]},
                           max_bytes=1048576 if strict_response else None,
                           json=generation_body(prompt, schema, max_output_tokens))
    result = response.json()
    candidate = result["candidates"][0]
    if metadata is not None:
        metadata.update(generation_metadata(model, candidate, result.get("usageMetadata")))
    parts = candidate["content"]["parts"]
    if strict_response and (len(result["candidates"]) != 1 or candidate.get("finishReason") != "STOP"
                            or len(parts) != 1 or not isinstance(parts[0].get("text"), str)):
        raise GeminiRequestError("Expected one complete text response.")
    text = parts[0]["text"]
    return text
