"""Freeze the experiment separately from its authorization. No service configuration here."""
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from benchmark.controlled import evaluation, plans, preflight as pf
from benchmark.correctness.suite import digest
from reviewiq import connectors, persistent_prompt

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "test-results" / "phase3h5c6b"
EXPERIMENT = "reviewiq-3h5c6b-minimum-01"
LIVE = OUT / "live" / EXPERIMENT
MODEL = "gemini-3.5-flash-lite"
URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
PINS = {
    "manifest_sha256": "6512683abee536b27a7f57c1b95569f622aa913739ff0b2d2bd2704107d9bc70",
    "registry_sha256": "cf8e2d8f790ac2e6f9957369f31dd97a2836ca4ec0ca53975028ee49769b9c4d",
    "protocol_sha256": "a35456c2d6b8b2fa268e1fd959b30c7abf825cf660de194ac2c597710662a503",
    "plan_sha256": "24b4533f1de4d1e6140dcbbe31f486054e79e3f36fb04ddcc49064270b74ca10",
}
DATASET = "2f5bc8b57a47b9d79a18e6a540755050bc5ab8baf4f2d77220f482492ee32fe4"
SUPPLEMENT = "78277f033b23751e39d33b06debbeb33db4ffd283c60adf3320574a7b04bfd84"
DEV = ("req-001", "req-002", "req-009", "req-013")
ORDER = [(key, arm) for key, arms in zip((*DEV, "supp-01"), ("AE", "EA", "AE", "EA", "ABCE"), strict=True)
         for arm in arms]


def check(value):
    if not value:
        raise ValueError("Minimum screening integrity or authorization check failed.")


@dataclass(frozen=True)
class Limits:
    prices: plans.Prices = plans.Prices("0.30", "2.50")
    max_usd: str = "0.30"
    total: int = 12
    per_run: int = 12
    per_request: int = 1
    per_dev: int = 2
    per_supplement: int = 4
    max_bytes: int = 13066
    output: int = 8192
    timeout_seconds: int = 45

    def __post_init__(self):
        for n, ceiling in ((self.total, 12), (self.per_run, 12), (self.per_dev, 2), (self.per_supplement, 4)):
            check(type(n) is int and 0 <= n <= ceiling)
        check(self.per_request == 1 and self.max_bytes == 13066 and self.output == 8192
              and self.timeout_seconds == 45 and plans.amount(self.max_usd) <= plans.amount("0.30"))
        check(plans.amount(self.prices.input_rate) > 0 and plans.amount(self.prices.output_rate) > 0)

    def case_cap(self, key):
        check(key in (*DEV, "supp-01"))
        return self.per_dev if key in DEV else self.per_supplement


@dataclass(frozen=True)
class Approval:
    fingerprint: str = ""
    attempts: int = 0


def serialize(build):
    gen = build.generation
    body = connectors.generation_body(gen.prompt, gen.schema, gen.size["output_tokens"])
    return persistent_prompt._json(body).encode("utf8")


class Experiment:
    def __init__(self, limits=Limits(), *, local_tokens=False):
        self.limits = limits
        self.inventory = pf.Inventory()
        self.builds, report = pf.preflight(self.inventory, local_tokens)
        self.manifest = report["manifest_sha256"]
        self.design = plans.design("minimum", self.builds, self.manifest, limits.prices)
        self.bodies = tuple(serialize(self.build(item)) for item in self.design["requests"])
        self.pin = digest(self.terms())
        self.verify()

    def build(self, item):
        return self.builds[item["case"]][item["arms"][0]]

    def terms(self):
        return dict(experiment=EXPERIMENT, model=MODEL, endpoint=URL, plan="minimum", **PINS,
                    dataset=DATASET, supplemental=SUPPLEMENT, limits=asdict(self.limits),
                    admission_units=131072, retries=0, redirects=False, order=self.design["requests"])

    def verify(self):
        plan = self.design
        plans.verify_plan(plan)
        check(plan["name"] == "minimum" and all(plan[k] == v for k, v in PINS.items()))
        check(self.inventory.dev.fingerprint == DATASET and self.inventory.supplement.fingerprint == SUPPLEMENT)
        check(pf.registry()["registry_sha256"] == PINS["registry_sha256"] and plans.PROTOCOL == PINS["protocol_sha256"])
        check(self.manifest == PINS["manifest_sha256"] and self.pin == digest(self.terms()))
        check(pf.MODEL == MODEL and pf.OUTPUT == self.limits.output and pf.LIMIT == 131072)
        evaluation._check_manifest(self.inventory, self.builds, plan)
        check(len(self.bodies) == len(plan["requests"]) == len({r["request_sha256"] for r in plan["requests"]}) == 12)
        for index, (key, arm) in enumerate(ORDER):
            item = plan["requests"][index]
            check(item["case"] == key and item["arms"] == [arm])
            row = self.build(item).record
            check(row["model"] == MODEL and row["strategy"] == "semantic" and row["top_k"] == 5
                  and row["mandatory_complete"] and row["admitted"])
            self.check_wire(index, self.bodies[index])

    def check_wire(self, index, body):
        item = self.design["requests"][index]
        check(body == self.bodies[index] and sha256(body).hexdigest() == item["request_sha256"])
        check(len(body) == item["request_bytes"] <= self.limits.max_bytes
              and item["output_tokens"] == self.limits.output and len(body)+self.limits.output <= pf.LIMIT)

    def reservation(self, index):
        return self.limits.prices.cost(len(self.bodies[index]), self.limits.output)

    def authorize(self, approval):
        self.verify()
        caps = self.limits
        check(approval.fingerprint == self.pin and type(approval.attempts) is int
              and approval.attempts == len(self.bodies) <= min(caps.total, caps.per_run))
        counts = Counter(r["case"] for r in self.design["requests"])
        check(all(n <= caps.case_cap(key) for key, n in counts.items()))
        check(sum(self.reservation(i) for i in range(len(self.bodies))) <= plans.amount(caps.max_usd))

    def proposal(self):
        self.verify()
        rows = []
        for index, item in enumerate(self.design["requests"]):
            rows.append(dict(**item, number=index+1, input_proxy=(item["request_bytes"]+3)//4,
                             local_prompt_tokens=self.build(item).record.get("local_prompt_tokens"),
                             reserve_usd=str(self.reservation(index))))
        reserved = sum(self.reservation(i) for i in range(len(rows)))
        return dict(terms=self.terms(), approval_sha256=self.pin, requests=rows, authorized_attempts=0,
                    external_requests=0, request_bytes=sum(len(b) for b in self.bodies),
                    input_proxy=sum(r["input_proxy"] for r in rows), output_ceiling=self.design["output_upper_bound"],
                    estimated_usd=self.design["estimated_usd"], reservation_usd=str(reserved),
                    within_cap=reserved <= plans.amount(self.limits.max_usd), actual_bill_usd=None)
