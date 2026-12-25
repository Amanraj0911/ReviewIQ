"""Frozen inputs and experiment design. Never pass target labels to a retriever."""
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path

from reviewiq.chunking import Budget
from reviewiq.embed_snapshot import manifest
from reviewiq.hybrid import Ranking
from reviewiq.index import source_lines

ROOT = Path(__file__).parent
VERSION = "persistent-v1"
BUDGET = Budget(target=80, maximum=512, overlap=36)
SPLITS = ("dev", "heldout")
ARMS = ("bm25", "semantic", "dependency", "hybrid", "dependency-seeded", "hybrid-seeded")
CONFIGS = {
    "default": Ranking(),
    "lexical2": Ranking(lexical=2),
    "semantic2": Ranking(semantic=2),
    "dependency2": Ranking(dependency=2),
    "depth10": Ranking(depth=10),
    "constant10": Ranking(constant=10),
}


def ranking(arm, config, k):
    if arm not in ARMS or config not in CONFIGS or type(k) is not int or not 1 <= k <= 10:
        raise ValueError("Invalid persistent experiment.")
    if arm.startswith("hybrid"):
        return replace(CONFIGS[config], top_k=k)
    if config != "default":
        raise ValueError("Only hybrid arms support alternative configurations.")
    return Ranking(top_k=k, lexical=int(arm == "bm25"), semantic=int(arm == "semantic"),
                   dependency=int(arm.startswith("dependency")))


@dataclass(frozen=True)
class Query:
    repo: str
    external_id: int
    sha: str
    split: str
    query: str
    seed: str


@dataclass
class Suite:
    fingerprint: str
    snapshots: dict
    queries: dict
    labels: dict

    def cases(self, split):
        return {key: q for key, q in self.queries.items() if q.split == split}


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate dataset field.")
    return dict(pairs)


def load(root=ROOT):
    payload = [(root / f"{name}.json").read_text(encoding="utf8")
               for name in ("sources", "queries", "labels")]
    fingerprint = hashlib.sha256("\n".join(payload).encode()).hexdigest()
    sources, inputs, labels = [json.loads(text, object_pairs_hook=_unique) for text in payload]
    if not inputs or inputs.keys() != labels.keys():
        raise ValueError("Query and label IDs differ.")
    snapshots, files, queries = {}, {}, {}
    if len({repo["id"] for repo in sources.values()}) != len(sources):
        raise ValueError("Repository identities must be distinct.")
    for name, repo in sources.items():
        seed = repo["entry"]
        base = repo["files"]
        head = {p: s for p, s in (base | repo["delta"]).items() if s is not None}
        if (repo["split"] not in SPLITS or repo["base"] == repo["head"] or
                not base.get(seed) or not head.get(seed) or base[seed] == head[seed]):
            raise ValueError("Expected a changed PR entry path in two distinct revisions.")
        for revision, contents in (("base", base), ("head", head)):
            data = dict(external_id=repo["id"], name=name, owner="synthetic", sha=repo[revision],
                        files=[dict(path=p, content=s) for p, s in sorted(contents.items())])
            manifest(data)
            snapshots[name, revision] = data
            files[name, data["sha"]] = contents
    for key, row in sorted(inputs.items()):
        name, sha = row["repo"], row["sha"]
        repo = sources.get(name)
        gold = labels[key]
        if (not repo or (name, sha) not in files or not row["query"].strip() or
                (gold["external_id"], gold["sha"]) != (repo["id"], sha)):
            raise ValueError(f"Invalid scope for {key}.")
        ranges = set()
        for path, start, end, grade in gold["targets"]:
            lines = source_lines(files[name, sha].get(path, ""))
            if (any(type(i) is not int for i in (start, end, grade)) or (path, start, end) in ranges
                    or grade not in (1, 2) or not 1 <= start <= end <= len(lines)
                    or not any(line.strip() for line in lines[start-1:end])):
                raise ValueError(f"Invalid or duplicate source target for {key}.")
            ranges.add((path, start, end))
        queries[key] = Query(name, repo["id"], sha, repo["split"], row["query"], repo["entry"])
    return Suite(fingerprint, snapshots, queries, labels)
