"""Checkpoint one active observation per strategy and case."""
from collections import Counter
import json
import os
from pathlib import Path
import tempfile

from .metrics import summarize


def atomic_write(path, text):
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf8",dir=path.parent,delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def checkpoint(path, result):
    atomic_write(path,json.dumps(result,indent=2)+"\n")


def aggregate(result):
    mode = result["mode"]
    completed = {}
    for arm,group in result["arms"].items():
        rows = group["cases"]
        by_id = {r["case"]:r for r in rows if "error" not in r}
        if len({r["case"] for r in rows}) != len(rows):
            raise ValueError("Duplicate benchmark pair")
        completed[arm] = by_id
        counts,tokens = Counter(),Counter()
        reports = 0
        for row in rows:
            counts.update(row.get("counts",{}))
            for measurement in [*row.get("history",[]),row]:
                usage = measurement.get("provider",{}).get("token_usage",{})
                if usage:
                    tokens.update(usage)
                    reports += 1
        group.update(completed=len(by_id),counts=dict(counts),tokens=dict(tokens),
                     usage_reports=reports,metrics=summarize(counts,mode))
    if len(completed)==2:
        common = sorted(set.intersection(*(set(rows) for rows in completed.values())))
        paired = {}
        for arm,rows in completed.items():
            counts = Counter()
            for key in common:
                counts.update(rows[key]["counts"])
            paired[arm] = summarize(counts,mode)
        result["paired"] = dict(cases=common,metrics=paired)


def recover_plan(result, suite, arms, fingerprint, prompt_version, output_limit):
    if (result.get("mode") != "live" or result.get("suite_sha256") != fingerprint
            or result.get("prompt_version") != prompt_version):
        raise ValueError("Incompatible live benchmark suite or prompt")
    groups = result["arms"]
    if not groups or set(groups)-set(arms):
        raise ValueError("Unknown retrieval strategy")
    ids = sorted({row["case"] for group in groups.values() for row in group["cases"]})
    if not ids or set(ids)-suite.keys():
        raise ValueError("Unknown or empty benchmark case set")
    manifest = result.get("configuration")
    models = {row["provider"]["model"] for group in groups.values() for row in group["cases"]
              if row.get("provider",{}).get("model")}
    if manifest:
        if (manifest.get("output_limit") != output_limit or manifest.get("strategies") != list(groups)
                or manifest.get("cases") != ids or manifest.get("embeddings") != "off"):
            raise ValueError("Incompatible benchmark configuration")
        models.add(manifest["model"])
    if len(models)!=1 or not next(iter(models)):
        raise ValueError("A single recorded model is required for recovery")
    for group in groups.values():
        rows = group["cases"]
        keys = {row["case"] for row in rows}
        if len(rows)!=len(keys):
            raise ValueError("Duplicate benchmark pair")
        for row in rows:
            if ("error" in row and "observation" in row) or ("error" not in row and "observation" not in row):
                raise ValueError("Ambiguous saved observation")
        for key in sorted(set(ids)-keys):
            rows.append(dict(case=key,error="Pending",context=[],outcomes=[],counts={}))
    return ids,tuple(groups),models.pop()
