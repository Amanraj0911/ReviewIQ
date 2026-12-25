"""The known failure is a development control, never a synthetic test case."""
import hashlib
from pathlib import Path

from .observations import Run
from .suite import Case, Labels, Suite, digest, read

ROOT = Path(__file__).resolve().parents[2]
VERSION = "sandbox-reference-v1"
KEY = "sandbox-dev"
# Integrity pins for optional local replay only. No provider content is distributed.
PINS = {
    "phase3h5b/metrics.json": "517b23f72c738440607eafa811f1050b89a74d4924f377df7235ae7328451972",
    "phase3h5b-attempt2/metrics.json": "7ff9978fd81f12f2b159a9d5aeb01557195d355dfc2b70d7a651fc1bb2f4d1fc",
    "phase3h5b-attempt2/report.json": "2e554af7ea653c27de3c1eb413078373e4c87a087f938df4446851acc4864c31",
}
# Independently audited in 3H.5C.1. The references are historical counts, not
# synthetic citations and not fresh checks of the original provider catalog.
CITATIONS = {"v4": 15, "v5": 16, "failure": 0}
SUPPORT = {1: "partial", 2: "partial", 3: "contradicted", 4: "partial"}


def suite():
    expected = [
        ("met", "Completed work cannot repeat."),
        ("met", "An in-flight operation cannot start twice."),
        ("gap", "The new veto also prevents an eligible retry."),
        ("met", "The existing attempt history remains intact."),
    ]
    requirements = [dict(criterion=i, verdict=status, explanation=text, behavior=text, alternatives=[])
                    for i, (status, text) in enumerate(expected, 1)]
    # No source snapshots or fabricated ranges in the sanitized control.
    labels = Labels(split="dev", family="sandbox", category="retry", domain="Payments", language="C#",
                    repository_id=1507512811, base="e5b04f144e5336a3e601db7e6afe530aaaa152a9",
                    head="743ac19e5cf1fe4d95d3027bf875f90bf3837fc5", requirements=requirements)
    return Suite(VERSION, digest([VERSION, KEY, labels.model_dump()]), {KEY: Case(labels, {}, None)})


def _saved(name):
    path = ROOT / "test-results" / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != PINS[name]:
        raise ValueError("Unexpected historical artifact.")
    return read(path)


def _local(arm, labels):
    if arm == "failure":
        failure = _saved("phase3h5b/metrics.json")
        if (failure["http"]["gemini"] != 503 or failure["v5"]["delivered"] != 0
                or failure["operational_outcome"] != "generation_failed"):
            raise ValueError("Different operational outcome.")
        return dict(generation="provider_failure", http_status=503, latency_ms=failure["durations_ms"]["endpoint"])
    report = _saved("phase3h5b-attempt2/report.json")
    audit = _saved("phase3h5b-attempt2/metrics.json")
    checks = report["checks"]
    if (report["id"] != audit["report_id"] or report["head"] != labels.head
            or report["comparison_base"] != labels.base or report["repository_id"] != labels.repository_id
            or sum(len(c["evidence"]) for c in checks) != audit["citations"]["valid"]
            or audit["citations"]["valid"] != audit["citations"]["proposed"] or audit["citations"]["valid"] != 16
            or any(r["origin"] != "accepted" for r in report["diagnostics"]["outcomes"])):
        raise ValueError("Historical scope or evidence mismatch.")
    usage = report["diagnostics"]["token_usage"]
    return dict(generation=report["generation"]["status"], findings=len(report["findings"]),
                assessments=[dict(criterion=c["criterion"], status=c["status"]) for c in checks],
                http_status=audit["gemini_status"], latency_ms=audit["timings_ms"]["endpoint"],
                input_tokens=usage["promptTokenCount"], output_tokens=usage["candidatesTokenCount"])


def recorded(arm, local=False):
    dataset = suite()
    control = read(ROOT / "benchmark/results/sandbox-baseline.json")
    if arm == "v4":
        configuration = dict(prompt=control["prompt"], retrieval=control["retrieval"], model=control["model"])
        obs = dict(generation="received", input_tokens=control["tokens"]["input"],
                   output_tokens=control["tokens"]["output"],
                   assessments=[dict(criterion=c["criterion"], status=c["actual"]) for c in control["criteria"]])
    elif arm in ("v5", "failure"):
        configuration = dict(prompt="review-v5-persistent", retrieval="semantic", top_k=5,
                             model="gemini-3.5-flash-lite",
                             allocation=dict(changed=12000, surrounding=4000, base=6000, head=6000))
        if arm == "v5":
            obs = dict(generation="received", input_tokens=31178, output_tokens=428, findings=0,
                       assessments=[dict(criterion=i, status="met") for i in range(1, 5)],
                       http_status=200, latency_ms=29894.895)
        else:
            obs = dict(generation="provider_failure", http_status=503, latency_ms=25994.851)
        if local:
            actual = _local(arm, dataset.cases[KEY].labels)
            if actual != obs:
                raise ValueError("Local observation differs from sanitized control.")
            obs = actual
    else:
        raise ValueError("Unknown historical control.")
    return Run(schema_version="observations-v1", dataset=VERSION, fingerprint=dataset.fingerprint,
               split="dev", strategy=arm, configuration=configuration, cases={KEY: obs})
