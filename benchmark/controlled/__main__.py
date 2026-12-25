"""Run offline evaluations with python -m benchmark.controlled."""
import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def offline(event, args):
    if event == "open" and Path(str(args[0])).name.lower() == ".env":
        raise RuntimeError("Controlled evaluation cannot load dotenv files.")
    if event in ("socket.__new__", "socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"):
        raise RuntimeError("Controlled evaluation has no network access.")


if __name__ == "__main__":
    sys.addaudithook(offline)

from benchmark import recovery
from benchmark.correctness.suite import digest, read
from . import evaluation, plans, reports, safety
from .preflight import Inventory, LIMIT, OUTPUT, availability, compare, preflight, registry, require

OUT = Path(__file__).resolve().parents[2] / "test-results" / "phase3h5c6a-audit"


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("registry", "dataset", "preflight", "compare", "plans", "simulate",
                                              "mock", "rescore", "history", "summary", "audit"))
    parser.add_argument("--out", action="store_true", help="Save under test-results/phase3h5c6a-audit")
    parser.add_argument("--plan", choices=plans.DESIGNS, help="Default full for scoring, minimum for simulation")
    parser.add_argument("--partial", action="store_true", help="Rescore a separate partial/observations.json")
    parser.add_argument("--local-tokens", action="store_true", help="Use the already installed Jina tokenizer")
    parser.add_argument("--history", action="store_true", help="Include archived regression in summary")
    parser.add_argument("--input-rate", help="USD per million input tokens")
    parser.add_argument("--output-rate", help="USD per million output tokens")
    sim = parser.add_argument_group("simulation only")
    sim.add_argument("--simulate-attempts", type=int, default=0)
    sim.add_argument("--run-limit", type=int)
    sim.add_argument("--total-limit", type=int)
    sim.add_argument("--per-case", type=int)
    sim.add_argument("--max-request-bytes", type=int, default=LIMIT-OUTPUT)
    sim.add_argument("--output-limit", type=int, default=OUTPUT)
    sim.add_argument("--max-usd")
    sim.add_argument("--outcome", choices=safety.OUTCOMES, default="received")
    args = parser.parse_args()
    if args.partial and args.operation != "rescore":
        parser.error("--partial is for checkpoint inspection with rescore")
    args.plan = args.plan or ("minimum" if args.operation == "simulate" else "full")
    return args


def output_dir(args):
    if args.partial:
        return OUT / args.plan / "partial"
    return OUT / args.plan if args.operation in ("mock", "summary", "rescore", "simulate") else OUT


def audit(inventory, builds, manifest, prices):
    """Exercise the actual imports with deterministic fixture answers and no dispatch."""
    stages = {}
    parent = None
    for name in plans.DESIGNS:
        fresh = evaluation.mock(builds, manifest, plan=name)
        data = fresh
        if parent is not None:
            data = evaluation.import_completed(inventory, builds, manifest, name, parent, digest(parent))
        before = evaluation.rescore(inventory, builds, manifest, data, prices, plan=name)
        if parent is not None:
            data["responses"] = {sha: fresh["responses"][sha] for sha in before["pending_requests"]}
        after = evaluation.rescore(inventory, builds, manifest, data, prices, plan=name)
        require(after["progress"]["complete"])
        stages[name] = dict(plan_sha256=after["plan_sha256"], progress=after["progress"],
                            costs=after["costs"], observations_sha256=after["observations_sha256"],
                            parent_sha256=after["parent_sha256"], control=after["dev"]["A"]["micro"])
        if name == "full":
            pending = set(before["pending_requests"])
            stages[name]["additional_H_cases"] = [k for k in inventory.dev.cases
                                                   if builds[k]["H"].record["request_sha256"] in pending]
        parent = data
    return dict(manifest_sha256=manifest, stages=stages, source="scripted", external_attempts=0)


def simulate(args, plan, prices):
    authorized = args.simulate_attempts
    caps = safety.Caps(authorized, authorized if args.run_limit is None else args.run_limit,
                       authorized if args.total_limit is None else args.total_limit,
                       plan["per_case_limit"] if args.per_case is None else args.per_case,
                       args.max_request_bytes, args.output_limit, prices, args.max_usd)
    with TemporaryDirectory() as directory:
        journal = safety.Simulation(Path(directory)/"run", plan, caps)
        reason = "complete"
        for request in plan["requests"]:
            state = journal.step("simulation", request["request_sha256"], args.outcome)
            if state != "received":
                reason = state
                break
        return dict(**journal.status(), reason=reason, plan=args.plan, plan_sha256=plan["plan_sha256"])


def run(args):
    op = args.operation
    if op == "registry":
        return {op: registry()}
    if op == "history":
        return {op: evaluation.history_replay()}
    inventory = Inventory()
    if op == "dataset":
        return {op: inventory.metadata}
    prices = None
    if args.input_rate is not None or args.output_rate is not None:
        prices = plans.Prices(args.input_rate, args.output_rate)
        prices.cost(0, 0)
    builds, flight = preflight(inventory, args.local_tokens)
    manifest = flight["manifest_sha256"]
    if op == "audit":
        return {op: audit(inventory, builds, manifest, prices)}
    result = dict(registry=flight["registry"], dataset=flight["dataset"], preflight=flight)
    if op in ("compare", "summary"):
        result["compare"] = dict(**compare(builds), availability=availability(inventory, builds),
                                 manifest_sha256=manifest)
    if op in ("plans", "summary", "simulate"):
        result["plans"] = plans.plans(builds, manifest, prices)
    if op == "simulate":
        result[op] = simulate(args, result["plans"][args.plan], prices)
    if op in ("mock", "rescore", "summary"):
        data = (read(output_dir(args)/"observations.json") if op == "rescore"
                else evaluation.mock(builds, manifest, plan=args.plan))
        result["rescore" if op == "rescore" else "mock"] = evaluation.rescore(
            inventory, builds, manifest, data, prices, plan=args.plan)
        if op != "rescore":
            result["observations"] = data
    if op == "summary" and args.history:
        result["history"] = evaluation.history_replay()
    if op == "summary":
        return result
    return {k: v for k, v in result.items() if k in (op, "observations")}


def main():
    args = arguments()
    data = run(args)
    md = reports.markdown(data)
    if args.out:
        out = output_dir(args)
        out.mkdir(parents=True, exist_ok=True)
        observations = out/"observations.json"
        if "observations" in data and observations.exists():
            require(data["observations"] == read(observations), "Refusing to overwrite different observations.")
        for k, value in data.items():
            if k != "observations" or not observations.exists():
                recovery.checkpoint(out/(k+".json"), value)
        if args.operation == "summary":
            recovery.checkpoint(out/"summary.json", dict(
                plan=args.plan, progress=data["mock"]["progress"], costs=data["mock"]["costs"],
                external_requests=0, generation_attempts=0, manifest_sha256=data["preflight"]["manifest_sha256"],
                registry=data["registry"], dataset=data["dataset"], sizes=reports.sizes(data["preflight"]),
                differences=data["compare"]["summary"], duplicates=len(data["compare"]["duplicates"]),
                plans={k: {f: v for f, v in p.items() if f != "requests"} for k, p in data["plans"].items()},
                scripted={g: {a: x["micro"] for a, x in data["mock"][g].items()} for g in ("dev", "supplemental")},
                history_included="history" in data))
        recovery.atomic_write(out/(args.operation+".md"), md)
    print(md)


if __name__ == "__main__":
    main()
