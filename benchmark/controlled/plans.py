"""Prospective budgets only. One possible observation per unique wire request."""
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations
import re

from .preflight import OUTPUT, digest, differences, registry, require

SCREEN = ("req-001", "req-002", "req-009", "req-013")
DESIGNS = {
    "minimum": ("AE", "ABCE", "Screen V6 on four development pairs and probe each factor on one challenge.",
                "No population estimate, interactions or promotion."),
    "balanced": ("ABEF", "ABCDEFGH", "Prompt by format on development and all interactions on challenges.",
                 "No adaptive comparison on frozen development. Challenges are purposive."),
    "full": ("ABCDEFGH", "ABCDEFGH", "All single-factor contrasts and interactions within each population.",
             "Cannot test line selection on frozen development or quantify sampling variance."),
}
STOP = ["Stop before exceeding any cap or on input, catalog or manifest drift.",
        "Stop on uncertain delivery, timeout, HTTP error, invalid envelope or integrity failure.",
        "Stop at the fixed inventory. No replacement samples or unplanned extensions."]

# These are the frozen offline designs. A change requires a new experiment definition.
PINS = {
    "minimum": "24b4533f1de4d1e6140dcbbe31f486054e79e3f36fb04ddcc49064270b74ca10",
    "balanced": "f7b127705926a12f6db63e9bbfba0ad0509c3161a15ca755aa50e059cd652389",
    "full": "bd1db0bccb24a29a26ef25c1ccb3de8286547985a84c6ac8a55f6b730f51d6d6",
}
PROTOCOL = digest(["controlled-v2", "requirements-v1", "defect-f1-v1", "strict-fn-v1",
                   "single-attempt", "scripted-retrieval", "bound-judgments-v1"])


def amount(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,9})?", value),
            "Supply a nonnegative decimal amount with at most nine decimal places.")
    return Decimal(value)


@dataclass(frozen=True)
class Prices:
    """User-supplied USD rates per million tokens. There is no built-in price."""
    input_rate: str
    output_rate: str

    def cost(self, inputs, outputs):
        return (amount(self.input_rate)*inputs + amount(self.output_rate)*outputs) / 1_000_000


def plan_id(plan):
    return digest([plan[k] for k in ("name", "manifest_sha256", "requests", "stopping_conditions")])


def verify_plan(plan):
    require(plan_id(plan) == plan["plan_sha256"] == PINS.get(plan["name"]),
            "Plan or request manifest differs from the frozen design.")
    require(plan["protocol_sha256"] == PROTOCOL and plan["registry_sha256"] == registry()["registry_sha256"])


def extension(previous, target):
    """Return the new requests in target order. A failed subset check never schedules replacements."""
    verify_plan(previous)
    verify_plan(target)
    require(previous["manifest_sha256"] == target["manifest_sha256"])
    old = {r["request_sha256"] for r in previous["requests"]}
    require(old < {r["request_sha256"] for r in target["requests"]}, "Expected a strict plan extension.")
    return [r for r in target["requests"] if r["request_sha256"] not in old]


def design(name, builds, manifest, prices=None):
    require(isinstance(name, str) and name in DESIGNS, "Unknown controlled evaluation plan.")
    dev, extra, supports, limits = DESIGNS[name]
    unique, cohorts = {}, {}
    for group, arms in (("dev", dev), ("supplemental", extra)):
        keys = [k for k, case in builds.items() if case["A"].record["population"] == group]
        if name == "minimum":
            keys = SCREEN if group == "dev" else ("supp-01",)
        contrasts = {}
        for index, key in enumerate(keys):
            rows = {a: builds[key][a].record for a in arms}
            for a, b in combinations(arms, 2):
                pair = differences(rows[a], rows[b])
                if len(pair["dimensions"]) == 1:
                    counts = contrasts.setdefault(a+b, Counter())
                    counts["identical"] += int(not pair["changed"]["request"])
                    counts["request"] += int(pair["changed"]["request"])
                    counts["coordinates"] += int(pair["changed"]["coordinates"])
            # Deterministic rotation. The first arm owns an observation, the rest are aliases.
            start = index % len(arms)
            for arm in arms[start:] + arms[:start]:
                row = rows[arm]
                require(row["admitted"] and row["mandatory_complete"] and row["population"] == group)
                sha = row["request_sha256"]
                entry = unique.setdefault(sha, dict(case=key, request_sha256=sha, arms=[],
                                                    request_bytes=row["request_bytes"], output_tokens=OUTPUT))
                require(entry["case"] == key)
                entry["arms"].append(arm)
        cohorts[group] = dict(arms=arms, cases=list(keys), slots=len(arms)*len(keys), contrasts=contrasts,
                              unique=sum(r["case"] in keys for r in unique.values()))
    queue = list(unique.values())
    sizes = [r["request_bytes"] for r in queue]
    proxy, outputs = sum((x+3)//4 for x in sizes), OUTPUT*len(queue)
    local = [builds[r["case"]][r["arms"][0]].record.get("local_prompt_tokens") for r in queue]
    result = dict(name=name, manifest_sha256=manifest, populations=cohorts, requests=queue,
                  protocol_sha256=PROTOCOL, registry_sha256=registry()["registry_sha256"],
                  slots=sum(c["slots"] for c in cohorts.values()), unique=len(queue),
                  proposed_attempt_limit=len(queue), per_case_limit=max(Counter(r["case"] for r in queue).values()),
                  max_request_bytes=max(sizes), request_bytes=sum(sizes), output_upper_bound=outputs,
                  estimated_input_tokens=proxy, estimated_total_tokens=proxy+outputs,
                  input_proxy="Sum of ceil(wire bytes / 4). Provider tokens may differ in either direction.",
                  local_prompt_tokens=sum(local) if None not in local else None,
                  estimated_usd=str(prices.cost(proxy, outputs)) if prices else None,
                  reserve_usd=str(prices.cost(sum(sizes), outputs)) if prices else None,
                  rates_per_million_usd=vars(prices) if prices else None, billed_usd=None,
                  authorized_external_attempts=0, actual_attempts=0, stopping_conditions=STOP,
                  supports=supports, limitations=limits)
    result["plan_sha256"] = plan_id(result)
    verify_plan(result)
    return result


def plans(builds, manifest, prices=None):
    return {name: design(name, builds, manifest, prices) for name in DESIGNS}
