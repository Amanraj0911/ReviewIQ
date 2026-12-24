"""Acquire a complete, bounded source manifest from immutable GitHub Git objects."""
import base64
import hashlib
import json
from pathlib import PurePosixPath
import re

from .connectors import IGNORED_DIRECTORIES, SOURCE_EXTENSIONS, configured, github_get
from .embed_snapshot import manifest, unique_fields
from .knowledge import KnowledgeError, content_bytes, git_path


MODES = {"040000": "tree", "100644": "blob", "100755": "blob",
         "120000": "blob", "160000": "commit"}


def _object_id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-fA-F]{40}", value):
        raise KnowledgeError("Expected a full GitHub Git object ID.")
    return value.lower()


def _digest(kind, body):
    header = f"{kind} {len(body)}\0".encode("ascii")
    return hashlib.sha1(header + body, usedforsecurity=False).hexdigest()


def _tree_entries(tree, root):
    nodes = tree.get("tree")
    if (tree.get("truncated") is not False or _object_id(tree.get("sha")) != root
            or not isinstance(nodes, list) or len(nodes) > 4096):
        raise KnowledgeError("Incomplete, mismatched or oversized Git tree.")
    # Rebuild each directory's Git object. A missing entry changes its parent's ID.
    directories = {"": root}
    children = {"": []}
    paths = set()
    for node in nodes:
        if not isinstance(node, dict):
            raise KnowledgeError("Invalid Git tree entry.")
        path = git_path(node.get("path"))
        content_bytes(path)
        mode = node.get("mode")
        oid = _object_id(node.get("sha"))
        if (path in paths or len(path) > 512 or not isinstance(mode, str)
                or mode not in MODES or node.get("type") != MODES[mode]):
            raise KnowledgeError("Duplicate, invalid or unsupported Git tree entry.")
        paths.add(path)
        parent, _, name = path.rpartition("/")
        if mode == "040000":
            directories[path] = oid
            children.setdefault(path, [])
        name = name.encode("utf-8")
        sort_key = name + (b"/" if mode == "040000" else b"")
        entry = mode.lstrip("0").encode("ascii") + b" " + name + b"\0" + bytes.fromhex(oid)
        children.setdefault(parent, []).append((sort_key, entry))
    if children.keys() != directories.keys():
        raise KnowledgeError("Missing Git tree parent.")
    for path, entries in children.items():
        body = b"".join(entry for _, entry in sorted(entries))
        if _digest("tree", body) != directories[path]:
            raise KnowledgeError("Git tree content does not match its object ID.")
    return sorted(nodes, key=lambda node: node["path"])


def _exclusion(node):
    if node["mode"] == "160000":
        return "submodule"
    if node["mode"] == "120000":
        return "symlink"
    path = PurePosixPath(node["path"])
    if any(part.startswith(".") or part in IGNORED_DIRECTORIES for part in path.parts):
        return "excluded_path"
    if path.suffix.lower() not in SOURCE_EXTENSIONS:
        return "unsupported_extension"
    return None


def _blob(data, oid, size):
    encoded = data.get("content")
    if (data.get("encoding") != "base64" or not isinstance(encoded, str)
            or _object_id(data.get("sha")) != oid or type(data.get("size")) is not int
            or data["size"] != size or data.get("truncated", False) is not False):
        raise KnowledgeError("Incomplete or mismatched Git blob.")
    try:
        body = base64.b64decode(encoded.replace("\n", "").replace("\r", ""), validate=True)
    except ValueError:
        raise KnowledgeError("Invalid Git blob encoding.") from None
    if len(body) != size or _digest("blob", body) != oid:
        raise KnowledgeError("Git blob content does not match its object ID.")
    return body


def acquire(client, external_id, sha):
    """Return Phase 3C manifest and revision metadata. Performs no database operations."""
    repo = configured()["repo"]
    if (not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
            or any(part in (".", "..") for part in repo.split("/"))):
        raise KnowledgeError("Configure GITHUB_REPO as owner/name.")
    if type(external_id) is not int or not 0 < external_id < 2**63:
        raise KnowledgeError("Invalid GitHub repository ID.")
    sha = _object_id(sha)

    def get(endpoint="", limit=262144, **params):
        response = github_get(client, repo, endpoint, max_bytes=limit, **params)
        if response.status_code != 200 or "link" in response.headers or "content-range" in response.headers:
            raise KnowledgeError("Unexpected partial or paginated GitHub response.")
        try:
            value = json.loads(response.content, object_pairs_hook=unique_fields)
        except (ValueError, RecursionError):
            raise KnowledgeError("Invalid GitHub JSON response.") from None
        if not isinstance(value, dict):
            raise KnowledgeError("Invalid GitHub object.")
        return value

    def verify_repository():
        info = get()
        name = info.get("full_name")
        if (type(info.get("id")) is not int or info["id"] != external_id
                or not isinstance(name, str) or name.lower() != repo.lower()):
            raise KnowledgeError("GitHub repository identity mismatch.")
        return name.split("/")

    owner, name = verify_repository()
    commit = get("git/commits/" + sha)
    if _object_id(commit.get("sha")) != sha or not isinstance(commit.get("tree"), dict):
        raise KnowledgeError("GitHub returned a different or incomplete commit.")
    root = _object_id(commit["tree"].get("sha"))
    tree = get("git/trees/" + root, limit=4*1024**2, recursive=1)
    candidates, exclusions = [], []
    total = 0
    for node in _tree_entries(tree, root):
        if node["type"] == "tree":
            continue
        reason = _exclusion(node)
        if reason:
            exclusions.append(dict(path=node["path"], reason=reason))
            continue
        size = node.get("size")
        if type(size) is not int or not 0 <= size <= 60000:
            raise KnowledgeError("Missing or excessive Git blob size.")
        total += size
        if len(candidates) >= 30 or total > 524288:
            raise KnowledgeError("GitHub source count or total byte limit exceeded.")
        candidates.append(node)

    files = []
    blobs = {}
    for node in candidates:
        oid = node["sha"].lower()
        if oid not in blobs:
            blobs[oid] = _blob(get("git/blobs/" + oid), oid, node["size"])
        body = blobs[oid]
        if len(body) != node["size"]:
            raise KnowledgeError("Inconsistent Git blob size.")
        if b"\0" in body:
            exclusions.append(dict(path=node["path"], reason="binary_nul"))
            continue
        try:
            content = body.decode("utf-8")
        except UnicodeDecodeError:
            exclusions.append(dict(path=node["path"], reason="non_utf8"))
            continue
        files.append(dict(path=node["path"], content=content))
    verify_repository()
    data = dict(external_id=external_id, owner=owner, name=name, sha=sha, files=files)
    manifest(data)
    return data, dict(scope="github-source-v1", tree_sha=root, exclusions=exclusions)
