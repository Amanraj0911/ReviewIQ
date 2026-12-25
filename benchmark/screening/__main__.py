"""Separate front door for the fixed minimum experiment. Defaults to offline preparation."""
import argparse
import sys

from benchmark import recovery
from benchmark.controlled import reports
from benchmark.controlled.__main__ import offline
from benchmark.controlled.plans import Prices

from . import runner
from .spec import Approval, Experiment, LIVE, Limits, OUT


def plan_markdown(plan):
    terms = plan["terms"]
    lines = ["# Minimum synthetic development screen", "", "Prepared offline. Zero live attempts authorized.", "",
             f"Experiment {terms['experiment']} uses {terms['model']}.",
             f"Approval SHA-256 {plan['approval_sha256']}", ""]
    for name in ("dataset", "supplemental", "manifest_sha256", "registry_sha256", "protocol_sha256", "plan_sha256"):
        lines.append(f"- {name} {terms[name]}")
    lines += ["", "Semantic Top-K 5 uses scripted candidates. The local tokenizer counts prompt text only.",
              "A uses V5 rows, B uses V5 grouped, C uses V5 rows with adaptive allocation and E uses V6 rows.",
              "The other three use existing allocation. No benchmark answers or judgments are sent.", ""]
    reports.table(lines, ["Order", "Case", "Arm", "Wire bytes", "Input proxy", "Jina prompt", "Output cap",
                          "USD reserve", "Request SHA-256"],
                  ((r["number"], r["case"], r["arms"][0], r["request_bytes"], r["input_proxy"],
                    r["local_prompt_tokens"], r["output_tokens"], r["reserve_usd"], r["request_sha256"])
                   for r in plan["requests"]))
    caps = terms["limits"]
    prices = caps["prices"]
    lines.extend([f"Total wire bytes {plan['request_bytes']}. Input proxy {plan['input_proxy']}. "
                  f"Maximum output {plan['output_ceiling']} tokens.",
                  f"Rates per million tokens are USD {prices['input_rate']} input and USD {prices['output_rate']} output.",
                  f"Proxy plus maximum output costs USD {plan['estimated_usd']}. One input token per byte plus maximum "
                  f"output reserves USD {plan['reservation_usd']} against USD {caps['max_usd']}. Billing is unknown.",
                  "", "The proxy rounds up bytes divided by four per body. Provider accounting can differ.",
                  "One run, one attempt per hash, two per development case, four for the supplemental case. "
                  "No retries, redirects, fallback, automatic recovery or additional requests. "
                  "An uncertain handoff consumes its slot. A failure ends the experiment.", ""])
    return "\n".join(lines)


def result_markdown(result):
    lines = ["# Minimum screening journal", "", f"Source {result['source']}. "
             f"External attempts {result['external_attempts']}. Mock attempts {result['mock_attempts']}. "
             f"Completed {result['completed']}. Pending {result['pending']}.",
             f"Local reservations USD {result['reserved_usd']}. Behavioral support awaits independent review.", ""]
    reports.table(lines, ["Order", "Case", "Arm", "State", "HTTP", "Finish", "Input", "Candidate", "Thinking",
                          "Total", "ms", "Estimated USD"],
                  ((r["position"], r["case"], r["arms"][0], r["state"],
                    *(r["telemetry"].get(k) for k in ("http_status", "finish_reason", "input_tokens",
                      "candidate_tokens", "thinking_tokens", "total_tokens", "latency_ms", "estimated_usd")))
                   for r in result["requests"]))
    # Render only trusted IDs, numeric values and enumerated outcomes. No free-form provider text.
    score = result["scores"]
    for group in ("dev", "supplemental"):
        lines.extend([f"## {group}", ""])
        reports.table(lines, ["Arm", "Case", "AC", "Expected", "Validated", "Outcome", "Support"],
                      ((a, k, r["criterion"], r["expected"], r["actual"], r["outcome"], r["support"])
                       for a, arm in score[group].items() for k, case in arm["cases"].items() for r in case["criteria"]))
    summary = reports.markdown({"rescore": score})
    lines.extend([summary[summary.index("## Rescore results"):]])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "mock", "inspect", "execute"), nargs="?", default="prepare")
    parser.add_argument("--input-rate", default="0.30")
    parser.add_argument("--output-rate", default="2.50")
    parser.add_argument("--local-tokens", action="store_true")
    parser.add_argument("--approve", default="")
    parser.add_argument("--attempts", default=0, type=int)
    args = parser.parse_args()
    if args.operation != "execute":
        sys.addaudithook(offline)
    limits = Limits(prices=Prices(args.input_rate, args.output_rate))
    if args.operation == "execute":
        result = runner.execute(Approval(args.approve, args.attempts), limits)
        folder = LIVE
    else:
        exp = Experiment(limits, local_tokens=args.local_tokens)
        if args.operation == "prepare":
            proposal = exp.proposal()
            report = plan_markdown(proposal)
            # A different tokenizer option changes the file hash even with the same terms.
            if LIVE.exists() or LIVE.is_symlink():
                print("Existing claim. Preview only. Archived proposal preserved.")
            else:
                OUT.mkdir(parents=True, exist_ok=True)
                recovery.checkpoint(OUT/"proposal.json", proposal)
                recovery.atomic_write(OUT/"proposal.md", report)
            print(report)
            return
        if args.operation == "inspect":
            print(result_markdown(runner.inspect(exp)))
            return
        folder, result = runner.demonstration(exp)
    report = result_markdown(result)
    recovery.checkpoint(folder/"results.json", result)
    recovery.checkpoint(folder/"observations.json", result["observations"])
    recovery.atomic_write(folder/"results.md", report)
    print(report)
    if result["completed"] != 12:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        # No traceback, provider body, credentials, headers or transport details on the console.
        sys.exit("Screening stopped. Check approval and inspect any existing journal read-only. Do not retry.")
