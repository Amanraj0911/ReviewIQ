"""Collect observations through the production Python APIs on isolated fixtures."""
from dataclasses import asdict
from math import isclose
import os
import platform
from time import perf_counter

from benchmark.postgres_fixture import isolated_postgres
from reviewiq import hybrid, semantic
from reviewiq.embeddings import LocalProvider
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig, connection
from . import indexing
from .metrics import aggregate, choose
from .suite import ARMS, BUDGET, CONFIGS, SPLITS, VERSION, ranking


def environment(config):
    with connection(config) as conn:
        pg, vector = conn.execute("SELECT current_setting('server_version'), extversion "
                                  "FROM pg_extension WHERE extname='vector'").fetchone()
    return dict(system=platform.system(), release=platform.release(), cpu=platform.processor(),
                logical_cpus=os.cpu_count(), python=platform.python_version(),
                postgres=pg, pgvector=vector)


def retrieve(config, provider, query, arm, variant, k):
    seed = query.seed if arm.endswith("-seeded") else None
    params = ranking(arm, variant, k)
    start = perf_counter()
    result = hybrid.search(config, provider, query.external_id, query.sha, query.query,
                           ranking=params, budget=BUDGET, seed_path=seed)
    elapsed = perf_counter() - start
    if (result["repository"]["external_id"], result["sha"]) != (query.external_id, query.sha):
        raise ValueError("Unexpected retrieval scope.")
    timings = dict(total=elapsed*1000, database=result["database_seconds"]*1000,
                   ranking=result["ranking_seconds"]*1000,
                   encode=result["encode_seconds"]*1000 if params.semantic else None)
    return result, timings


def coordinates(hits):
    return [(r["path"], r["start_line"], r["end_line"]) for r in hits]


def observe(config, provider, q, arm, variant, k):
    result, _ = retrieve(config, provider, q, arm, variant, k)
    hits = result["results"]
    if arm == "semantic":
        direct = semantic.search(config, provider, q.external_id, q.sha, q.query, budget=BUDGET, top_k=k)
        if (coordinates(direct["results"]) != coordinates(hits) or any(
                not isclose(a["similarity"], b["branches"]["semantic"]["score"], abs_tol=1e-6)
                for a, b in zip(direct["results"], hits, strict=True))):
            raise ValueError("Semantic branch differs from Phase 3D.")
    return dict(external_id=q.external_id, sha=q.sha, seed=result["seed_path"], timings=[],
                hits=[dict(path=h["path"], start_line=h["start_line"], end_line=h["end_line"],
                           tokens=provider.count(h["text"]), bytes=len(h["text"].encode()),
                           fused=h["fused_score"], scores={b: v["score"] for b, v in h["branches"].items()})
                      for h in hits])


def schedule(settings, selected=None):
    arms = ARMS if settings["strategy"] == "all" else [settings["strategy"]]
    jobs = {arm: (arm, settings["config"] if arm.startswith("hybrid") else "default") for arm in arms}
    if selected and selected != "default":
        jobs["hybrid-selected"] = ("hybrid", selected)
    return jobs


def collect(config, provider, cases, jobs, k, repeats):
    rows = {name: {} for name in jobs}
    order = list(jobs)
    for i, (key, q) in enumerate(cases.items()):
        # Untimed quality call also warms each path before the repeated measurements.
        for name, (arm, variant) in jobs.items():
            rows[name][key] = observe(config, provider, q, arm, variant, 10)
        for trial in range(repeats):
            shift = (i + trial) % len(order)
            for name in order[shift:] + order[:shift]:
                result, sample = retrieve(config, provider, q, *jobs[name], k)
                row = rows[name][key]
                if coordinates(result["results"]) != coordinates(row["hits"][:k]):
                    raise ValueError("Timed ranking differs from quality prefix.")
                row["timings"].append(sample)
    return rows


def index_cases(config, provider, suite, cases):
    corpora = {}
    for name in sorted({q.repo for q in cases.values()}):
        for rev in ("base", "head"):
            data = suite.snapshots[name, rev]
            report = indexing.write(config, provider, data)
            corpora[f"{name}-{rev}"] = dict(external_id=data["external_id"], sha=data["sha"],
                files=len(data["files"]), chunks=report["chunks"],
                bytes=sum(len(f["content"].encode()) for f in data["files"]))
    return corpora


def select(suite, tuning):
    if list(tuning) != list(CONFIGS) or any(rows.keys() != suite.cases("dev").keys() for rows in tuning.values()):
        raise ValueError("Selection requires the complete development grid.")
    return choose({name: aggregate(suite.labels, rows, 5) for name, rows in tuning.items()})


def run(suite, settings):
    directory = os.environ.get("REVIEWIQ_KB_MODEL_DIR")
    if not directory:
        raise ValueError("Set REVIEWIQ_KB_MODEL_DIR to the existing local model directory.")

    def factory():
        return LocalProvider(directory, device="cpu", maximum=BUDGET.maximum, batch_size=8)

    provider = factory()
    identity = provider.identity
    provider.encode(["Warm up local retrieval"])
    report = dict(version=VERSION, fingerprint=suite.fingerprint, settings=settings, model=asdict(identity),
                  load_ms=provider.load_seconds*1000, strategy=BUDGET.strategy(identity.tokenizer),
                  batch_size=8, corpora={}, observations={}, tuning={}, selected=None, indexing={})
    with isolated_postgres():
        config = DatabaseConfig.from_env()
        migrate(config)
        report["environment"] = environment(config)
        for split in SPLITS:
            if settings["split"] not in (split, "all"):
                continue
            cases = suite.cases(split)
            report["corpora"].update(index_cases(config, provider, suite, cases))
            jobs = schedule(settings, report["selected"])
            rows = collect(config, provider, cases, jobs, settings["top_k"], settings["repeats"])
            report["observations"][split] = rows
            if split == "dev" and settings["tune"]:
                grid = report["tuning"]
                grid["default"] = rows["hybrid"]
                for name in list(CONFIGS)[1:]:
                    grid[name] = {key: observe(config, provider, q, "hybrid", name, 5)
                                  for key, q in cases.items()}
                report["selected"] = select(suite, grid)
                print("Development choice", report["selected"], flush=True)
        if settings["indexing"]:
            report["indexing"] = indexing.measure(config, provider, factory, suite, settings["repeats"])
    return report
