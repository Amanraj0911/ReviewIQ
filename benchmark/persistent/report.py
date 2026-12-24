"""Offline scoring, timing distributions and human-readable comparisons."""
from dataclasses import asdict

from . import indexing
from .experiment import schedule, select
from .metrics import aggregate, summary
from .suite import BUDGET, CONFIGS, SPLITS, VERSION, ranking


def latency(rows):
    samples = [sample for row in rows for sample in row["timings"]]
    return {key: summary(s[key] for s in samples if s[key] is not None)
            for key in ("encode", "database", "ranking", "total")}


def evaluate(suite, raw):
    if raw["fingerprint"] != suite.fingerprint or raw["version"] != VERSION:
        raise ValueError("Wrong dataset version or fingerprint.")
    if (raw["configs"] != {name: asdict(config) for name, config in CONFIGS.items()}
            or raw["strategy"] != BUDGET.strategy(raw["model"]["tokenizer"])):
        raise ValueError("Incompatible ranking or chunking settings.")
    settings = raw["settings"]
    if settings.get("indexing"):
        expected = {f"{name}-{condition}" for name in ("parcel", "ledger") for condition in ("warm", "cold")}
        if (raw["indexing"].keys() != expected or
                any(len(samples) != settings["repeats"] for samples in raw["indexing"].values())):
            raise ValueError("Incomplete indexing experiment.")
    if bool(raw["tuning"]) != settings["tune"]:
        raise ValueError("Inconsistent tuning mode.")
    selected = select(suite, raw["tuning"]) if settings["tune"] else None
    if selected != raw["selected"]:
        raise ValueError("Invalid development selection.")
    splits = SPLITS if settings["split"] == "all" else (settings["split"],)
    if set(raw["observations"]) != set(splits):
        raise ValueError("Missing split.")
    report = {k: raw[k] for k in ("version", "fingerprint", "model", "environment", "strategy", "load_ms",
                                  "settings", "batch_size", "corpora", "selected", "configs")}
    report["scoring"] = "distinct-chunk-precision-v2"
    report["dev_grid"] = {name: aggregate(suite.labels, rows, 5)["macro"]
                          for name, rows in raw["tuning"].items()}
    report["indexing"] = indexing.summarize(raw["indexing"])
    report["results"] = {}
    k = settings["top_k"]
    for split in splits:
        cases = suite.cases(split)
        jobs = schedule(settings, selected if split == "heldout" else None)
        arms = raw["observations"][split]
        if arms.keys() != jobs.keys():
            raise ValueError("Missing strategy.")
        results = report["results"][split] = {}
        for name, rows in arms.items():
            if rows.keys() != cases.keys() or any(len(r["timings"]) != settings["repeats"] for r in rows.values()):
                raise ValueError("Incomplete observation set.")
            for key, row in rows.items():
                expected_seed = cases[key].seed if name.endswith("-seeded") else None
                if row["seed"] != expected_seed or len(row["hits"]) > 10:
                    raise ValueError("Invalid seed or result count.")
            results[name] = dict(parameters=asdict(ranking(*jobs[name], k)), milliseconds=latency(rows.values()),
                by_repo={repo: latency([rows[key] for key, q in cases.items() if q.repo == repo])
                         for repo in sorted({q.repo for q in cases.values()})},
                quality={str(cut): aggregate(suite.labels, rows, cut) for cut in sorted({1, 3, 5, 10, k})})
    return report


def pair(stat):
    return f"{stat['median']:.2f}/{stat['p95']:.2f}" if stat else "n/a"


def scores(m):
    return " | ".join(f"{m[key]:.3f}" if m[key] is not None else "n/a"
                      for key in ("recall", "precision", "hit_rate", "mrr", "ndcg"))


def markdown(report):
    k = str(report["settings"]["top_k"])
    lines = ["# Persistent synthetic retrieval", "", f"Dataset `{report['fingerprint']}`",
             "Precision counts distinct relevant chunks per K. Recall counts unique source targets.",
             "Each rank earns the highest grade among newly covered targets.",
             f"CPU model {report['model']['name']} loaded in {report['load_ms']:.2f} ms.",
             f"Timed K = {k}. Pairs show median/p95. Context uses Jina tokens including special tokens.",
             "No-target columns count queries returning anything and total irrelevant chunks.", ""]
    if report["dev_grid"]:
        lines += [f"## Development selection at five ({report['selected']})", "",
                  "| Variant | Recall | Precision | Hit rate | MRR | nDCG |", "|---|---|---|---|---|---|"]
        for name, values in report["dev_grid"].items():
            lines.append(f"| {name} | {scores(values)} |")
    for split, arms in report["results"].items():
        lines += ["", f"## {split}", "",
                  "| Arm | K | Recall | Precision | Hit rate | MRR | nDCG | No-target nonempty | Irrelevant |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for arm, result in arms.items():
            for cut, quality in result["quality"].items():
                absent = quality["absent"]
                lines.append(f"| {arm} | {cut} | {scores(quality['macro'])} | "
                             f"{absent['nonempty']}/{absent['n']} | {absent['hits']} |")
        lines += ["", "| Arm | n | Encode ms | Database ms | Ranking ms | Total ms | Tokens | Bytes |",
                  "|---|---|---|---|---|---|---|---|"]
        for arm, result in arms.items():
            times = result["milliseconds"]
            context = result["quality"][k]["context"]
            lines.append(f"| {arm} | {times['total']['n']} | " +
                         " | ".join(map(pair, [*times.values(), context["tokens"], context["bytes"]])) + " |")
        lines += ["", f"### Recall by query at {k}", "", "| Query | " + " | ".join(arms) + " |",
                  "|---|" + "---|" * len(arms)]
        cases = [arm["quality"][k]["cases"] for arm in arms.values()]
        for key in cases[0]:
            cells = [f"{c[key]['recall']:.2f}" if "recall" in c[key]
                     else f"{c[key]['irrelevant']} irrelevant" for c in cases]
            lines.append(f"| {key} | " + " | ".join(cells) + " |")
    if report["indexing"]:
        lines += ["", "## Paired indexing in milliseconds", "",
                  "| Mode | Chunks | Reused | New | Calls | n | Init | Plan | Encode | Storage | Total |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for mode, row in report["indexing"].items():
            times = row["milliseconds"]
            lines.append(f"| {mode} | {row['chunks']} | {row['reuse_rate']:.1%} | {row['generated']} | "
                         f"{row['inference_calls']} | {times['total']['n']} | " +
                         " | ".join(map(pair, times.values())) + " |")
    return "\n".join(lines) + "\n"
