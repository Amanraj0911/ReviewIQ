"""Recompute scores offline from sanitized benchmark live observations."""
import argparse
import json
from pathlib import Path

from .metrics import score_case
from .recovery import aggregate
from .run import load_suite, markdown, suite_fingerprint


def rescore(record):
    if record["mode"] != "live" or record["suite_sha256"] != suite_fingerprint():
        raise ValueError("Expected live observations from this fixture suite")
    suite = load_suite()
    for group in record["arms"].values():
        for row in group["cases"]:
            _,labels = suite[row["case"]]
            docs = [dict(path=p,start=a,end=b) for p,a,b in row["context"]]
            if "error" in row:
                counts,outcomes = score_case(labels,None,[],{},docs,(0,0))
            else:
                obs = row["observation"]
                counts,outcomes = score_case(labels,obs["checks"],obs["findings"],
                                            obs["diagnostics"],docs,obs["reference_counts"])
            row.update(counts=dict(counts),outcomes=outcomes)
    aggregate(record)
    record["description"] = "Offline rescoring of supplied Gemini benchmark observations."
    return record


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations",type=Path)
    parser.add_argument("--out",type=Path,default=Path("benchmark-results"))
    args = parser.parse_args()
    result = rescore(json.loads(args.observations.read_text(encoding="utf8")))
    args.out.mkdir(parents=True,exist_ok=True)
    (args.out/"rescored.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf8")
    (args.out/"rescored.md").write_text(markdown(result),encoding="utf8")
