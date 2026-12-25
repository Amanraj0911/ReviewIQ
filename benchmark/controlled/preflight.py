"""Build real request bodies from verified local inputs. Never construct a provider client."""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from hashlib import sha256
from itertools import combinations, product
import json
from time import perf_counter_ns
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

from benchmark import allocation as fixtures, behavioral, compression
from benchmark.correctness import suite
from benchmark.correctness.suite import digest
from reviewiq import persistent_prompt as prompt, review_context

from . import challenges

FROZEN = "2f5bc8b57a47b9d79a18e6a540755050bc5ab8baf4f2d77220f482492ee32fe4"
MODEL = "gemini-3.5-flash-lite"
OUTPUT, LIMIT = 8192, 131072


def fixed_limits():
    settings = dict(REVIEWIQ_PERSISTENT_BUDGET=str(LIMIT), REVIEWIQ_PERSISTENT_OUTPUT_TOKENS=str(OUTPUT))
    return patch.object(prompt, "os", SimpleNamespace(getenv=settings.get))


def require(ok, message="Incompatible controlled experiment inputs."):
    if not ok:
        raise ValueError(message)


@dataclass(frozen=True)
class Arm:
    version: str
    policy: str
    format: str


ARMS = MappingProxyType({name: Arm(*dims) for name, dims in zip(
    "ABCDEFGH", product(compression.VERSIONS, fixtures.POLICIES, compression.FORMATS), strict=True)})


def registry():
    shared = dict(model=MODEL, strategy="semantic", top_k=5, retrieval_source="scripted",
                  output_tokens=OUTPUT, admission_limit=LIMIT, source_limits=asdict(review_context.ContextBudget()),
                  chunking=asdict(review_context.Retrieval().chunking), attempts_per_request=1, retries=0)
    arms = {}
    for key, arm in ARMS.items():
        config = dict(prompt_version=arm.version, evidence_format=arm.format, allocation_policy=arm.policy)
        arms[key] = dict(**config, config_sha256=digest([shared, config]))
    return dict(control="A", shared=shared, arms=arms, registry_sha256=digest([shared, arms]))


class Inventory:
    """Discard the held-out split immediately after aggregate integrity checks."""
    def __init__(self):
        frozen = suite.load()
        require(frozen.fingerprint == FROZEN)
        totals = {}
        for split, expected in (("dev", (16, 12, 10, 5)), ("heldout", (16, 14, 9, 5))):
            cases = frozen.select(split)
            n = Counter(t.verdict for case in cases.values() for t in case.labels.requirements)
            require((len(cases), n["met"], n["gap"], n["unverified"]) == expected)
            totals[split] = dict(cases=len(cases), criteria=sum(n.values()), **n)
        self.dev = suite.Suite(frozen.version, frozen.fingerprint, frozen.select("dev"))
        self.supplement, self.offers = challenges.load()
        self.metadata = dict(fingerprint=FROZEN, splits=totals, supplemental_sha256=self.supplement.fingerprint,
                             supplemental_cases=len(self.supplement.cases),
                             supplemental_criteria=sum(len(c.labels.requirements) for c in self.supplement.cases.values()))

    def inputs(self, key):
        # No labels or annotations in the adapter's input type.
        if key in self.dev.cases:
            return self.dev.cases[key].review_input, None
        if key in self.supplement.cases:
            return self.supplement.cases[key].review_input, self.offers[key]
        raise ValueError("Only registered development inputs are eligible.")


@dataclass
class Build:
    record: dict
    generation: prompt.GenerationInput


def _hash(text):
    return sha256(text.encode("utf8")).hexdigest()


def _build(key, name, prepared, initial, timing, tokenizer):
    arm = ARMS[name]
    ctx = prepared.context
    started = perf_counter_ns()
    gen = prompt.build(prepared, version=arm.version, evidence_format=arm.format)
    build_ms = (perf_counter_ns()-started)/1e6
    row, normalized = compression._measure(gen, arm.version, arm.format, tokenizer)
    instructions, serialized = gen.prompt.split("\nDATA\n", 1)
    wire = json.loads(serialized)
    require(set(normalized) == {"pull_request", "ticket", "availability", "limitations", "evidence"})
    require(set(normalized["ticket"]) == {"key", "summary", "description", "criteria"})
    rows = normalized.pop("evidence")
    expected, _ = prompt._evidence(ctx)
    require(rows == expected and gen.visible.catalog.entries == ctx.catalog.entries)
    coords = [(r["side"], r["path"], r["line"]) for r in rows]
    require(len(set(coords)) == len(rows))
    mandatory = [r for r in rows if r["role"] == "changed"]
    require(ctx.mandatory_complete and row["mandatory"] == len(mandatory))
    pins = ctx.pr
    row.update(case=key, arm=name, population="supplemental" if key.startswith("supp-") else "dev",
               **registry()["arms"][name], repository=pins.repo, repository_id=pins.repository_id,
               base_revision=pins.base, head_revision=pins.head, criteria=len(pins.criteria),
               model=MODEL, retrieval_source="scripted", strategy="semantic", top_k=5,
               candidates_sha256=initial, selected_evidence_sha256=digest(rows),
               mandatory_sha256=digest(mandatory), mandatory_complete=True,
               coordinates_sha256=digest(sorted(coords)), order_sha256=digest(coords),
               text_sha256=digest(sorted((k, r["quote"]) for k, r in zip(coords, rows))),
               classifications_sha256=digest(sorted((k, r["kind"], r["role"]) for k, r in zip(coords, rows))),
               references_sha256=digest(sorted((k, r.get("ref_id")) for k, r in zip(coords, rows))),
               visible_evidence_sha256=_hash(prompt._json(wire["evidence"])),
               metadata_sha256=digest(normalized), instructions_sha256=_hash(instructions + "\nDATA\n"),
               prompt_sha256=_hash(gen.prompt), schema_sha256=_hash(prompt._json(gen.schema)),
               raw_bytes=ctx.report["budget"]["used"]["total"],
               citable_by_side={s: sum(r["side"] == s and "ref_id" in r for r in rows) for s in ("base", "head")},
               scope=ctx.report["availability"]["scope"], admitted=row["estimated_units"] <= row["limit"],
               preparation_ms=round(timing[0], 4), allocation_ms=round(timing[1], 4), prompt_ms=round(build_ms, 4),
               actual_input_tokens=None, actual_output_tokens=None, provider_latency_ms=None, billed_cost=None)
    require(row["output_tokens"] == OUTPUT and row["limit"] == LIMIT)
    return Build(row, gen)


def verify_pair(a, b):
    for field in ("case", "repository_id", "repository", "base_revision", "head_revision", "criteria",
                  "candidates_sha256", "mandatory_sha256", "model", "strategy", "top_k", "limit", "output_tokens"):
        require(a[field] == b[field], "Pair differs on fixed field " + field)


def prepare(inventory, key, tokenizer=None):
    item, offers = inventory.inputs(key)
    require(type(item) is suite.Input)
    item.verified_lines()
    builds = {}
    with fixed_limits():
        for policy in fixtures.POLICIES:
            start = perf_counter_ns()
            ctx, calls, elapsed = fixtures.assemble(item, policy, offers)
            prepared = behavioral.prepared(ctx, item.base)
            timing = (perf_counter_ns()-start)/1e6, elapsed
            retrieval = ctx.report["retrieval"]
            require(len(calls) == 2*len(item.criteria) and retrieval["options"] == asdict(review_context.Retrieval()))
            require(ctx.report["budget"]["limits"] == registry()["shared"]["source_limits"])
            require(ctx.pr.repository_id == item.repository_id and (ctx.pr.base, ctx.pr.head) == (item.base, item.head)
                    and ctx.pr.criteria == [c.text for c in item.criteria])
            require(all(s["status"] in ("ok", "empty") for s in retrieval["searches"]))
            initial = digest(calls)
            for name, arm in ARMS.items():
                if arm.policy == policy:
                    builds[name] = _build(key, name, prepared, initial, timing, tokenizer)
                    verify_pair(builds["A"].record, builds[name].record)
    return {k: builds[k] for k in ARMS}


def manifest_id(inventory, records):
    # Bind the exact stable inputs, decisions and wire identities. Timings and optional token estimates vary.
    stable = [{k: v for k, v in row.items() if not k.endswith("_ms") and k != "local_prompt_tokens"}
              for row in records]
    return digest([inventory.metadata, registry(), stable])


def preflight(inventory, local_tokens=False):
    tokenizer, version = compression._tokenizer() if local_tokens else (None, None)
    builds = {k: prepare(inventory, k, tokenizer) for k in (*inventory.dev.cases, *inventory.supplement.cases)}
    records = [b.record for case in builds.values() for b in case.values()]
    return builds, dict(dataset=inventory.metadata, registry=registry(), records=records,
                        local_tokenizer=version, external_requests=0, generation_attempts=0,
                        manifest_sha256=manifest_id(inventory, records))


def differences(left, right):
    verify_pair(left, right)
    dimensions = [key for key in ("prompt_version", "evidence_format", "allocation_policy")
                  if left[key] != right[key]]
    require(dimensions)
    flags = {k: left[k+"_sha256"] != right[k+"_sha256"] for k in (
        "coordinates", "order", "text", "classifications", "references", "selected_evidence",
        "visible_evidence", "instructions", "schema", "metadata", "request")}
    if "allocation_policy" not in dimensions:
        require(not flags["selected_evidence"] and not flags["metadata"])
    if "prompt_version" not in dimensions:
        require(not flags["schema"])
    flags["metadata_only"] = flags["request"] and not any(flags[k] for k in
        ("instructions", "schema", "visible_evidence")) and dimensions == ["allocation_policy"]
    flags["classification_and_refs_only"] = (
        dimensions == ["allocation_policy"] and flags["classifications"] and flags["references"]
        and not any(flags[k] for k in ("coordinates", "order", "text", "metadata", "instructions", "schema")))
    return dict(dimensions=dimensions, changed=flags)


def compare(builds):
    summary, details, duplicates = {}, {}, []
    for key, arms in builds.items():
        details[key] = {}
        for a, b in combinations(ARMS, 2):
            diff = differences(arms[a].record, arms[b].record)
            details[key][a+b] = diff
            group = arms[a].record["population"]
            counts = summary.setdefault(group, {}).setdefault(a+b, Counter())
            counts["cases"] += 1
            counts["identical"] += int(not diff["changed"]["request"])
            counts.update({k: int(v) for k, v in diff["changed"].items()})
        groups = defaultdict(list)
        for arm, build in arms.items():
            groups[build.record["request_sha256"]].append(arm)
        for fingerprint, group in groups.items():
            if len(group) > 1:
                first = arms[group[0]].generation
                for name in group[1:]:
                    other = arms[name].generation
                    require(first.prompt == other.prompt and first.schema == other.schema and
                            first.visible.catalog.entries == other.visible.catalog.entries)
                duplicates.append(dict(case=key, arms=group, request_sha256=fingerprint))
    return dict(summary=summary, cases=details, duplicates=duplicates)


def availability(inventory, builds):
    """Join annotations only after building. Count citable locations, including insufficient cases."""
    result = {}
    for group, dataset in (("dev", inventory.dev), ("supplemental", inventory.supplement)):
        cases = {}
        for key, case in dataset.cases.items():
            cases[key] = {}
            for arm, build in builds[key].items():
                entries = build.generation.visible.catalog.entries.values()
                coords = {(line.side, line.path, line.line) for line in entries}
                cases[key][arm] = fixtures._coverage(case.labels.requirements, coords)
        totals = {a: sum(sum(rows[a]) for rows in cases.values()) for a in ARMS}
        result[group] = dict(cases=cases, criteria=sum(len(row["A"]) for row in cases.values()), covered=totals)
    return result
