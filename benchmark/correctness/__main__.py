"""Validate, score or compare local requirement observations. Never generates reviews."""
import argparse
import json
from pathlib import Path

from benchmark.recovery import atomic_write
from . import history
from .observations import Run, baseline
from .report import inventory, markdown
from .scoring import BASELINES, compare, evaluate
from .suite import SPLITS, load, read

OUTPUT = Path(__file__).resolve().parents[2] / "benchmark-results"


def _replay(run):
    dataset = history.suite() if run.dataset == history.VERSION else load()
    return evaluate(dataset, run)


def _json(data):
    return json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="Print one synthetic input as JSON")
    inspect.add_argument("case")
    inspect.add_argument("--answers", action="store_true", help="Print the separate offline answer key instead")
    for name in ("validate", "baseline", "score", "compare", "history"):
        sub = commands.add_parser(name)
        sub.add_argument("--out", type=Path, help="Fresh directory below benchmark-results")
        sub.add_argument("--json", action="store_true", help="Print JSON instead of Markdown")
        if name in ("validate", "baseline"):
            sub.add_argument("--split", choices=("all", *SPLITS), default="all")
            sub.add_argument("--case")
        if name == "baseline":
            sub.add_argument("strategy", choices=BASELINES)
        if name == "score":
            sub.add_argument("observations", type=Path)
        if name == "compare":
            sub.add_argument("left", type=Path)
            sub.add_argument("right", type=Path)
        if name == "history":
            sub.add_argument("arm", choices=("v4", "v5", "failure"))
            sub.add_argument("--local", action="store_true", help="Verify original ignored artifacts")
    args = parser.parse_args(argv)
    run = None
    try:
        if args.command == "inspect":
            item = load().select(case=args.case)[args.case]
            print(_json((item.labels if args.answers else item.review_input).model_dump()), end="")
            return 0
        if args.out and (args.out.exists() or OUTPUT.resolve() not in args.out.resolve().parents):
            parser.error("Use a fresh subdirectory of benchmark-results.")
        if args.command == "validate":
            report = inventory(load(), args.split, args.case)
        elif args.command == "compare":
            report = compare(*(_replay(Run.model_validate(read(p))) for p in (args.left, args.right)))
        else:
            if args.command == "baseline":
                run = baseline(load(), args.strategy, args.split, args.case)
            elif args.command == "history":
                run = history.recorded(args.arm, args.local)
            else:
                run = Run.model_validate(read(args.observations))
            report = _replay(run)
        if args.out:
            args.out.mkdir(parents=True, exist_ok=False)
            if run:
                atomic_write(args.out / "observations.json", _json(run.model_dump(exclude_none=True)))
            atomic_write(args.out / "summary.json", _json(report))
            atomic_write(args.out / "summary.md", markdown(report))
            print("Wrote", args.out / "summary.md")
        elif args.json:
            print(_json(report), end="")
        else:
            print(markdown(report), end="")
    except (ValueError, KeyError, TypeError, OSError) as exc:
        # Validation exceptions can echo input strings from private observations.
        if args.command == "compare" and isinstance(exc, ValueError):
            parser.error("Incompatible or invalid observations. Match dataset, fingerprint, cases and criteria.")
        parser.error(f"{type(exc).__name__}. Check dataset, selection, observation format and output path.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
