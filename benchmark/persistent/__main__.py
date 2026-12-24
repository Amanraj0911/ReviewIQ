"""Run isolated synthetic retrieval or rescore a local observation file."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from benchmark.recovery import atomic_write
from reviewiq.migrate import MigrationError
from reviewiq.postgres import DatabaseUnavailable
from .experiment import run
from .report import evaluate, markdown
from .suite import ARMS, CONFIGS, SPLITS, load

OUTPUT = Path(__file__).resolve().parents[2] / "benchmark-results"


def parse(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True, help="Fresh directory inside benchmark-results")
    cli.add_argument("--rescore", type=Path, help="Trusted observations.json (offline)")
    cli.add_argument("--split", choices=("all", *SPLITS), default="all")
    cli.add_argument("--strategy", choices=("all", *ARMS), default="all")
    cli.add_argument("--config", choices=CONFIGS, default="default")
    cli.add_argument("--top-k", type=int, default=5, help="Timed result count, 1 to 10")
    cli.add_argument("--repeats", type=int, default=3, help="1 to 10")
    cli.add_argument("--tune", action="store_true", help="Full development selection before held-out evaluation")
    cli.add_argument("--indexing", action="store_true", help="Include paired indexing experiments")
    args = cli.parse_args(argv)
    if not args.out.resolve().is_relative_to(OUTPUT.resolve()) or args.out.exists():
        cli.error("Use a fresh directory under benchmark-results.")
    if not 1 <= args.top_k <= 10 or not 1 <= args.repeats <= 10:
        cli.error("Expected top-k and repeats in 1..10.")
    if args.config != "default" and args.strategy not in ("all", "hybrid", "hybrid-seeded"):
        cli.error("Alternative configurations apply to hybrid retrieval.")
    if args.tune and (args.strategy != "all" or args.split != "all" or
                      args.config != "default" or args.top_k != 5):
        cli.error("Tuning requires the full default comparison at five.")
    if args.rescore and (args.indexing or args.tune or args.strategy != "all" or args.config != "default"
                         or args.split != "all" or args.repeats != 3 or args.top_k != 5):
        cli.error("Rescoring uses the recorded settings.")
    return args


def main(argv=None):
    args = parse(argv)
    suite = load()
    out, source = args.out, args.rescore
    if source:
        raw = json.loads(source.read_text(encoding="utf8"))
    else:
        settings = {k: v for k, v in vars(args).items() if k not in ("out", "rescore")}
        raw = run(suite, settings)
        raw["configs"] = {name: asdict(config) for name, config in CONFIGS.items()}
    out.mkdir(parents=True, exist_ok=False)
    if not source:
        atomic_write(out / "observations.json", json.dumps(raw, allow_nan=False, indent=2))
    report = evaluate(suite, raw)
    atomic_write(out / "summary.json", json.dumps(report, allow_nan=False, indent=2))
    atomic_write(out / "summary.md", markdown(report))
    print("Wrote", out / "summary.md")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (DatabaseUnavailable, MigrationError, OSError, ValueError, KeyError, TypeError, AssertionError) as error:
        print(f"Benchmark failed ({type(error).__name__}). Check inputs, local model, Docker and output path.",
              file=sys.stderr)
        raise SystemExit(1)
