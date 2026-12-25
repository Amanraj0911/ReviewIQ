"""Measure paired writes on fresh synthetic repository identities in isolated storage."""
import json
import math

from reviewiq import incremental, semantic
from reviewiq.knowledge import transaction
from .metrics import summary
from .suite import BUDGET

TIMES = ("model_init_seconds", "planning_seconds", "encode_seconds",
         "storage_and_validation_seconds", "total_seconds")
COUNTS = ("chunks", "reused_from_baseline", "reused_within_target", "generated",
          "inference_calls", "boundaries_reused", "chunks_planned")


def write(config, provider, data, baseline=None):
    result = incremental.index_snapshot(config, data, provider, baseline_sha=baseline, budget=BUDGET)
    if not result["ready"] or result["chunks"] != result["vectors"]:
        raise ValueError("Incomplete benchmark snapshot.")
    return result


def inventory(config, provider, data):
    with transaction(config, read_only=True) as kb:
        revision, scope = semantic.resolve_scope(kb, data["external_id"], data["sha"],
                                                provider.identity, BUDGET.strategy(provider.identity.tokenizer))
        selection = revision, scope["strategy"], scope["model"]["id"]
        kb.require_searchable(*selection)
        if kb.source_map(revision) != {f["path"]: f["content"] for f in data["files"]}:
            raise ValueError("Revision contents differ from the frozen manifest.")
        return {(r["path"], r["start_line"], r["end_line"], r["content"]): json.loads(r["vector"])
                for r in kb.index_entries(*selection)}


def difference(left, right, tolerance):
    if not left or left.keys() != right.keys():
        raise ValueError("Full and incremental evidence differs.")
    error = 0.0
    for key in left:
        if not left[key]:
            raise ValueError("Empty comparison vector.")
        for a, b in zip(left[key], right[key], strict=True):
            delta = abs(a - b)
            if not math.isfinite(delta) or delta > tolerance:
                raise ValueError("Full and incremental values differ beyond tolerance.")
            error = max(error, delta)
    return error


def trial(config, warm, factory, suite, name, identity, cold, reverse):
    # Both replicas start with the same indexed base. Only one writer may consult it.
    results, vectors, scores = {}, {}, {}
    probe = next(q for q in suite.queries.values() if q.repo == name and
                 q.sha == suite.snapshots[name, "head"]["sha"])
    modes = ["full", "incremental"]
    for offset, mode in enumerate(reversed(modes) if reverse else modes):
        replica = dict(external_id=identity + offset, name=f"trial-{identity + offset}")
        base, head = [suite.snapshots[name, rev] | replica for rev in ("base", "head")]
        write(config, warm, base)
        baseline = base["sha"] if mode == "incremental" else None
        row = write(config, factory() if cold else warm, head, baseline)
        if row["mode"] != mode or row["generated"] + row["reused"] != row["chunks"]:
            raise ValueError("Expected a fresh target in the requested mode.")
        repeat = write(config, warm, head, baseline)
        if (repeat["mode"] != "already_ready" or repeat["inference_calls"] or
                repeat["generated"] or repeat["existing_vectors"] != row["chunks"]):
            raise ValueError("Completed target required inference.")
        inventory(config, warm, base)
        vectors[mode] = inventory(config, warm, head)
        response = semantic.search(config, warm, head["external_id"], head["sha"], probe.query,
                                   budget=BUDGET, top_k=50)
        scores[mode] = {(hit["path"], hit["start_line"], hit["end_line"]): [hit["similarity"]]
                        for hit in response["results"]}
        if len(scores[mode]) != row["chunks"] or len(vectors[mode]) != row["chunks"]:
            raise ValueError("Probe does not cover the entire target.")
        results[mode] = dict(**{k: row[k] for k in TIMES + COUNTS},
                             reuse_rate=row["reused"]/row["chunks"],
                             repeat_calls=repeat["inference_calls"])
        if mode == "incremental":
            results["changes"] = row["file_counts"]
    results["max_vector_error"] = difference(vectors["full"], vectors["incremental"], 1e-5)
    results["max_score_error"] = difference(scores["full"], scores["incremental"], 1e-5)
    return results


def measure(config, warm, factory, suite, repeats):
    records = {}
    identity = 8000
    for name in ("parcel", "ledger"):
        for condition in ("warm", "cold"):
            samples = []
            for i in range(repeats):
                samples.append(trial(config, warm, factory, suite, name, identity, condition == "cold", i % 2))
                identity += 2
            records[f"{name}-{condition}"] = samples
    return records


def summarize(records):
    groups = {}
    for group, samples in records.items():
        for mode in ("full", "incremental"):
            rows = [sample[mode] for sample in samples]
            counts = {k: rows[0][k] for k in COUNTS + ("reuse_rate", "repeat_calls")}
            if any(row[k] != value for row in rows for k, value in counts.items()):
                raise ValueError("Inconsistent indexing counts.")
            groups[f"{group}-{mode}"] = dict(**counts, changes=samples[0]["changes"],
                milliseconds={k.removesuffix("_seconds"): summary(r[k]*1000 for r in rows) for k in TIMES})
    return groups
