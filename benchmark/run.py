"""Run with python -m benchmark.run --help from the repository root."""
import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import uuid

import httpx

from reviewiq.resilience import ProviderFailure, RetryPolicy
from reviewiq.connectors import GeminiRequestError, generate
from reviewiq.domain import PullRequest, parse_patch
from reviewiq.engine import PROMPT_VERSION, assessment_schema, prompt_for, validate
from reviewiq.evidence import build_catalog
from reviewiq.index import retrieve
from .legacy import legacy_bm25
from .recovery import aggregate, atomic_write, checkpoint, recover_plan
from .metrics import reference_counts, score_case, summarize

FIXTURES = Path(__file__).parent / "fixtures"
ARMS = ("legacy-bm25","dependency-aware-v1")
OUTPUT_LIMIT = 2048
MAX_REQUESTS = 24


def load_suite():
    inputs, labels = [json.loads((FIXTURES / name).read_text(encoding="utf8"))
                      for name in ("inputs.json","labels.json")]
    if inputs.keys() != labels.keys():
        raise ValueError("Input and label IDs differ")
    suite = {}
    for key, data in inputs.items():
        pr = PullRequest.model_validate(data)
        gold = labels[key]
        if len(gold["requirements"]) != len(pr.criteria):
            raise ValueError("Incomplete requirement labels")
        for label in gold["requirements"]:
            if label["verdict"] not in {"met","gap","unknown"} or bool(label["defect"]) != (label["verdict"]=="gap"):
                raise ValueError("Inconsistent ground truth")
        locations = gold["retrieval_targets"] + [p for label in gold["requirements"] for p in label["locations"]]
        if any(not 1 <= n <= len(pr.sources[path].splitlines()) for path,n in locations):
            raise ValueError("Invalid reference location")
        suite[key] = (pr,gold)
    return suite


def suite_fingerprint():
    return hashlib.sha256(b"".join((FIXTURES/f).read_bytes().replace(b"\r\n",b"\n")
                                 for f in ("inputs.json","labels.json"))).hexdigest()


def prepare(pr, arm, scope):
    files = [parse_patch(p) for p in pr.files]
    docs = legacy_bm25(pr) if arm == ARMS[0] else retrieve(pr, side="head", files=files)
    catalog = build_catalog(pr,files,docs,review_id=scope,expected_side="head")
    prompt = prompt_for(pr,catalog)
    schema = assessment_schema(len(pr.criteria))
    estimated_input = math.ceil((len(prompt.encode()) + len(json.dumps(schema).encode()))/4)
    return files,docs,catalog,prompt,schema,estimated_input


def mock_response(pr):
    # Scripted abstention exercises schema validation independently of gold labels.
    return [dict(criterion=i,status="unknown",reason="Synthetic abstention.",evidence=[])
            for i in range(1,len(pr.criteria)+1)]


def markdown(result):
    lines = [f"# ReviewIQ benchmark ({result['mode']})", "", result["description"], "",
             f"Suite fingerprint `{result['suite_sha256']}`", ""]
    for arm,group in result["arms"].items():
        lines += [f"## {arm}", "", "| Metric | Value |","| --- | ---: |"]
        for name,value in group["metrics"].items():
            lines.append(f"| {name} | {value:.1%} |" if value is not None else f"| {name} | n/a |")
        lines += ["",f"Completed {group['completed']} of {len(group['cases'])} cases.",
                  "", "Counts: "+json.dumps(group["counts"],sort_keys=True),
                  "", "Reported token usage: "+json.dumps(group["tokens"],sort_keys=True),
                  "", "| Case | Retrieved excerpts | Requirement outcomes |",
                  "| --- | ---: | --- |"]
        for row in group["cases"]:
            outcomes = ", ".join(f"AC{x['criterion']} {x['actual']} ({x['origin']})" for x in row["outcomes"])
            lines.append(f"| {row['case']} | {len(row['context'])} | {outcomes or row.get('error') or 'Retrieval only'} |")
        lines.append("")
    if "paired" in result:
        paired = result["paired"]
        lines += ["## Paired comparison", "", f"Shared completed cases ({len(paired['cases'])}): "+", ".join(paired["cases"]), "",
                  "| Metric | "+" | ".join(paired["metrics"])+" |",
                  "| --- | "+" | ".join("---:" for _ in paired["metrics"])+" |"]
        for metric in next(iter(paired["metrics"].values())):
            values = [m[metric] for m in paired["metrics"].values()]
            lines.append("| "+metric+" | "+" | ".join("n/a" if v is None else f"{v:.1%}" for v in values)+" |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=["offline","mock","live"],default="offline")
    parser.add_argument("--strategy",choices=["both",*ARMS],default="both")
    parser.add_argument("--case",action="append",help="Select a case ID (repeatable)")
    parser.add_argument("--max-requests",type=int,default=0,help="Authorized live request ceiling (1-24)")
    parser.add_argument("--resume",type=Path,help="Recover failed pairs from a live JSON checkpoint into a fresh output directory")
    parser.add_argument("--out",type=Path,default=Path("benchmark-results"))
    args = parser.parse_args(argv)
    suite = load_suite()
    ids = sorted(set(args.case or suite))
    if set(ids)-suite.keys():
        parser.error("Unknown case ID")
    arms = ARMS if args.strategy=="both" else (args.strategy,)
    fingerprint = suite_fingerprint()
    descriptions = dict(offline="Offline retrieval measurements.",mock="Scripted provider simulation for pipeline testing.",
                        live="Gemini responses scored against frozen synthetic labels.")
    result = dict(mode=args.mode,description=descriptions[args.mode],suite_sha256=fingerprint,
                  prompt_version=PROMPT_VERSION,arms={})
    expected_model = None
    if args.resume:
        if args.mode!="live" or args.case or args.strategy!="both":
            parser.error("Resume uses live mode and the saved case and strategy selection")
        result = json.loads(args.resume.read_text(encoding="utf8"))
        ids,arms,expected_model = recover_plan(result,suite,ARMS,fingerprint,PROMPT_VERSION,OUTPUT_LIMIT)
    else:
        for arm in arms:
            result["arms"][arm] = dict(cases=[dict(case=k,error="Pending",outcomes=[],context=[],counts={}) for k in ids])
    path = args.out / (args.mode+".json")
    with ExitStack() as stack:
        # Force the lexical comparison even when the application has local embeddings.
        previous_directory = os.environ.get("EMBEDDING_MODEL_DIR")
        os.environ["EMBEDDING_MODEL_DIR"] = ""
        if previous_directory is None:
            stack.callback(os.environ.pop,"EMBEDDING_MODEL_DIR",None)
        else:
            stack.callback(os.environ.__setitem__,"EMBEDDING_MODEL_DIR",previous_directory)
        plan = []
        input_hash = hashlib.sha256()
        for arm in arms:
            for row in result["arms"][arm]["cases"]:
                key = row["case"]
                scope = uuid.uuid4().hex if args.mode=="live" else f"benchmark/{arm}/{key}"
                data = prepare(suite[key][0],arm,scope)
                if args.mode=="live":
                    # Hash the wire inputs with a stable scope, keeping actual provider IDs review-local.
                    stable = build_catalog(suite[key][0],data[0],data[1],review_id="compatibility",expected_side="head")
                    canonical = [arm,key,prompt_for(suite[key][0],stable),data[4]]
                    input_hash.update(json.dumps(canonical,sort_keys=True).encode())
                context = [[d["path"],d["start"],d["end"]] for d in data[1]]
                if args.resume and "estimated_input" in row and (row["context"] != context or row["estimated_input"] != data[-1]):
                    raise ValueError("Saved retrieval or prompt configuration differs")
                if row.get("error") == "Pending":
                    counts,_ = score_case(suite[key][1],None,[],{},data[1],(0,0))
                    row.update(context=context,estimated_input=data[-1],counts=dict(counts))
                if "error" in row:
                    plan.append((arm,row,data,context))
        signature = input_hash.hexdigest()
        if args.resume and result.get("configuration",{}).get("input_sha256",signature) != signature:
            parser.error("Saved prompt or retrieval inputs differ")
        count = len(plan)
        if not count:
            print("All planned cases already completed.")
            return 0
        if args.mode=="live" and not count <= args.max_requests <= MAX_REQUESTS:
            parser.error("Supply a ceiling covering the pending pairs, up to 24 attempts")
        estimate = sum(data[-1] for _,_,data,_ in plan)
        print(f"{count} pending pairs. Estimated first-attempt input {estimate} tokens (4 bytes/token). "
              f"Live output ceiling {OUTPUT_LIMIT} tokens/attempt.")
        remaining = args.max_requests
        if args.mode=="live":
            if path.exists():
                parser.error("Choose a fresh output directory to preserve existing observations")
            max_input = estimate + (remaining-count)*max(data[-1] for _,_,data,_ in plan)
            phrase = f"SEND {remaining}"
            print(f"Including retries: up to {remaining} attempts, estimated input up to {max_input} tokens, "
                  f"output limit up to {remaining*OUTPUT_LIMIT} tokens.")
            try:
                consent = input(f"Authorize sending synthetic ticket and source data to Gemini. Type {phrase}: ")
            except EOFError:
                consent = ""
            if consent != phrase:
                parser.error("Live evaluation requires explicit authorization")
            from dotenv import load_dotenv
            load_dotenv(dotenv_path=Path(".env"))
            model = os.getenv("GEMINI_MODEL")
            if not model or (expected_model and model != expected_model):
                parser.error("Configure the matching Gemini model before recovery")
            policy = RetryPolicy.configured()
            client = stack.enter_context(httpx.Client(timeout=60))
            result["configuration"] = dict(model=model,cases=ids,strategies=list(arms),
                                           output_limit=OUTPUT_LIMIT,embeddings="off",input_sha256=signature)
            session = dict(authorized=remaining,attempts_reserved=0,retry_policy=vars(policy))
            result.setdefault("sessions",[]).append(session)
            args.out.mkdir(parents=True,exist_ok=True)
            aggregate(result)
            # Exclusive creation prevents concurrent sessions from writing the same run.
            with path.open("x",encoding="utf8") as initial:
                json.dump(result,initial)
        args.out.mkdir(parents=True,exist_ok=True)
        for index,(arm,row,data,context) in enumerate(plan):
            key = row["case"]
            pr,labels = suite[key]
            files,docs,catalog,prompt,schema,estimate = data
            history = row.pop("history",[])
            if row.get("error") != "Pending":
                history.append(dict(row))
            row.clear()
            retrieval_counts,_ = score_case(labels,None,[],{},docs,(0,0))
            row.update(case=key,context=context,estimated_input=estimate,outcomes=[],counts=dict(retrieval_counts),error="Pending")
            if history:
                row["history"] = history

            def reserve():
                nonlocal remaining
                # Leave one attempt for every later case.
                if remaining <= count-index-1:
                    return False
                remaining -= 1
                session["attempts_reserved"] += 1
                row["error"] = "InterruptedOrInFlight"
                row["attempts_reserved"] = row.get("attempts_reserved",0)+1
                checkpoint(path,result)
                return True

            def record_failure(event):
                row.setdefault("attempt_errors",[]).append(event)
                checkpoint(path,result)

            diagnostics,metadata = {},{}
            checks,findings,raw = None,[],[]
            try:
                if args.mode=="live":
                    reply = generate(client,prompt,schema=schema,metadata=metadata,max_output_tokens=OUTPUT_LIMIT,
                                     budget=reserve,on_failure=record_failure)
                    raw = json.loads(reply)
                elif args.mode=="mock":
                    raw = mock_response(pr)
                if args.mode!="offline":
                    checks,findings,_ = validate(pr,files,docs,raw,catalog=catalog,expected_side="head",diagnostics=diagnostics)
                row.pop("error")
            except ProviderFailure as exc:
                row.update(error=exc.diagnostic["category"],provider_error=exc.diagnostic)
            except (GeminiRequestError,httpx.HTTPError,ValueError,RuntimeError,KeyError,IndexError,TypeError) as exc:
                row["error"] = type(exc).__name__
            if metadata:
                row["provider"] = metadata
            refs = reference_counts(raw,catalog) if checks is not None else (0,0)
            if args.mode == "live" and checks is not None:
                # Keep only measurements needed for offline rescoring.
                row["observation"] = dict(
                    checks=[dict(status=c["status"], evidence=[
                        {k:r[k] for k in ("path","line","side")} for r in c["evidence"]]) for c in checks],
                    findings=[{k:f[k] for k in ("criterion","placement","path","line") if k in f} for f in findings],
                    diagnostics={k:diagnostics[k] for k in ("accepted","received","rejected","model_unknown","missing")},
                    reference_counts=refs)
            counts,row["outcomes"] = score_case(labels,checks,findings,diagnostics,docs,refs)
            if args.mode == "mock":
                counts = Counter({k:v for k,v in counts.items()
                                  if k not in {"correct","tp","fp","fn","negative","false_alarm"}})
                row["outcomes"] = [{k:x[k] for k in ("criterion","actual","origin")} for x in row["outcomes"]]
            row["counts"] = dict(counts)
            if args.mode == "live":
                aggregate(result)
                checkpoint(path,result)
    aggregate(result)
    prefix = args.out / args.mode
    checkpoint(path,result)
    atomic_write(prefix.with_suffix(".md"),markdown(result))
    print(f"Wrote {prefix}.json and {prefix}.md")
    return int(any("error" in row for group in result["arms"].values() for row in group["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
