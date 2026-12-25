# Behavioral assessment candidate (Phase 3H.5C.3)

**The production default remains `review-v5-persistent`.** The internal candidate `review-v6-behavioral` asks for the relevant state, the expected effect and what the proposed implementation does. Its deterministic checks can withhold a verdict when those reported facts disagree. There has been no live evaluation of this candidate.

## Why compare behavior

In the saved v5 Sandbox observation, the review approved all four criteria. All 16 citations resolved. The change replaced a conditional retry check with a rejection for any existing matching payment. That prevented successful and pending duplicates as required. For a failed payment of the same amount it also prevented another eligible attempt. The service returned before reaching the gateway. AC3 was incorrectly marked Met. A policy definition and a test expecting retries could not show a reachable invocation in the changed implementation.

| Question | What can answer it |
|---|---|
| Was this line actually supplied for this repository and revision? | Provenance checks on issued IDs and pinned source. |
| Are the reported outcomes, relationship and verdict compatible? | The v6 consistency checks on one structured proposition. |
| Do the claimed behavior and verdict follow from the implementation? | Independent reasoning about the relevant control flow and assumptions. |
| What happened on a concrete execution? | An observed run under recorded inputs and environment. A test's source alone supplies no run result. |

## Selection and boundaries

The fixed FastAPI route still constructs the default service. Server-side experiments can construct a separate instance. These lines only create services when an existing preparation dependency is supplied.

~~~python
from reviewiq import behavioral
from reviewiq.persistent_review import PersistentReviewService

control = PersistentReviewService(preparation)
candidate = PersistentReviewService(preparation, prompt_version=behavioral.VERSION)
~~~

The [prompt builder](../reviewiq/persistent_prompt.py) allows just the two version strings. The HTTP input has no prompt, version, model, evidence or configuration override. Extra fields are rejected. Selection is recorded in `diagnostics.prompt_version` even on a skipped review. Calling a real review service can still access providers. Use the offline commands below for verification.

Both arms use the same [preparation](review-preparation.md), prompt-visible evidence map, ordered source serialization and [eligibility policy](evidence-policy.md). Semantic retrieval still defaults to five hits. The candidate changes the instruction prefix, version tag, response contract and acceptance checks. It uses the existing one generation stage, transport policy, pin recheck, request limit and history rules. It adds no repair, second review or fallback request. Existing transport retry settings are independent of this choice.

## Response contract

[Behavior](../reviewiq/behavioral.py) defines the bounded fields. [The engine](../reviewiq/engine.py) projects the typed model into the existing provider schema subset. Print the exact wire schema for four ACs with this command. The number of ACs controls the array bounds and maximum criterion ID.

~~~powershell
.\.venv\Scripts\python.exe -B -c "from reviewiq import engine, persistent_prompt as p; print(p._json(engine.assessment_schema(4, with_behavior=True)))"
~~~

Return one JSON array in ticket order. Use each integer criterion from 1 through N once. No extra keys or explicit null values are allowed. Text limits are described in the provider schema and checked locally. The validator maps by criterion and salvages valid siblings if a response misses the requested shape.

| Field | Contract |
|---|---|
| criterion, status, reason | Integer AC ID, `met`, `gap` or `unknown`, and a nonblank user-facing justification of at most 700 characters. |
| evidence | Supporting issued IDs. A decisive answer requires at least one Head ID. The combined distinct ID allowance across both lists is five. |
| behavior.condition, behavior.effect | One common condition and affirmative observable proposition. Include state and boundary details. Each fact is nonblank and at most 200 characters. |
| behavior.expected, behavior.observed | Compare `allowed` with `blocked` for eligibility, or `occurs` with `absent` for execution. For richer outcomes use `described` on both sides, with the required result in effect and proposed behavior in after. Only observed may be `unknown`. |
| behavior.before, behavior.after | Concise facts about previous and proposed behavior. Same 200-character bound. Omit before unless required by the change type. After is mandatory and can explain a missing link. |
| behavior.change | `removed`, `replaced`, `added`, `unchanged` or `uncompared`. Describe the relevant change in reason. |
| behavior.relation | `matches`, `conflicts` or `unclear`. |
| behavior.sufficiency | `sufficient` or `insufficient`. |
| behavior.counterevidence | Required array of contrary indications addressed in reason. Each ID is 1–32 characters and must resolve. Use an empty array when none apply. Unresolved conflicts require uncertainty. |
| finding | Optional for Gap only. Provide an actionable title of 1–120 characters, optional severity High, Medium or Low, an advisory suggestion up to 500 characters and optional supporting added Head anchor ID. |

This is one item from the scripted two-criterion development case `req-001`. Its IDs are valid only for that synthetic catalog.

~~~json
{
  "criterion": 2,
  "status": "gap",
  "reason": "Start rejects all repeats before Run.",
  "evidence": ["EpSRhMaQKtb0", "EgeohAiVYf20", "EgckzDz-WEBs", "E7-X-_B1Sars", "Es85hXvAyaJ8"],
  "behavior": {
    "condition": "Existing failed job resubmitted",
    "effect": "Worker runs",
    "expected": "occurs",
    "observed": "absent",
    "before": "The helper admitted failed jobs.",
    "after": "Start rejects all repeats before Run.",
    "change": "replaced",
    "relation": "conflicts",
    "sufficiency": "sufficient",
    "counterevidence": []
  },
  "finding": {
    "title": "Retain eligibility for failed work",
    "anchor": "EgeohAiVYf20"
  }
}
~~~

## Validation and escalation

1. Apply strict fields and bounds, criterion identity and the mandatory evidence gate. Duplicate IDs invalidate the corresponding answer, including a malformed duplicate. A missing answer stays missing.
2. Resolve primary and contrary IDs against the same request-visible catalog. Enforce revision, source role and membership. Reject duplicates, including across lists. A contrary reference cannot supply required Head support, change provenance or an inline anchor. Base-only answers cannot prove proposed behavior.
3. A definitive answer needs sufficient evidence. Comparable enum pairs must agree with the declared relation. For example, allowed versus blocked conflicts. Blocked versus blocked matches. Mixed families fail. Described effects require an explicit relation. Free text is never compared to infer equivalence. Only matches supports Met and only conflicts supports Gap.
4. Removed and replaced require a before summary and a deleted Base line. Replaced also requires an added Head line. Added requires a Head addition and omits before. Unchanged requires before and support on both sides. Uncompared omits before and makes no historical assertion. A renamed path retains its original Base identity. A deletion needs surviving Head support for a decisive claim. A missing comparison that affects the result warrants Unknown.
5. Explicit uncertainty requires insufficient evidence, unclear relation, observed unknown, uncompared, no before, no finding and two empty reference lists. The reason should explain the missing evidence. Findings use the existing placement checks. Unsupported anchors or unusable drafts fall back to summary placement without erasing a verified Gap.

| Diagnostic | Meaning |
|---|---|
| BEHAVIOR_ASSESSMENT_INCOMPLETE | Missing or malformed behavior, or an inconsistent uncertainty declaration. |
| BEHAVIOR_EVIDENCE_INSUFFICIENT | Definitive verdict despite insufficient evidence, unknown observation or unclear relation. |
| BEHAVIOR_CONTRADICTION | Incompatible outcome families, or the declared relation conflicts with the enum comparison. |
| BEHAVIOR_VERDICT_MISMATCH | Verdict does not follow the declared relation. |
| CHANGE_PROVENANCE_INVALID | Wrong before-summary presence or missing revision-specific change support. |

Behavioral rejections carry a safe explanation, `status=unknown` (Unverified), origin `rejected` and bounded codes in `diagnostics.outcomes`. Detailed rejection entries use stage `behavior` and the existing 30-entry limit. Citation failures keep stage `evidence`. Explicit abstentions use `model_unknown`. Missing and skipped checks retain their own origins. The scorer preserves these distinctions. A withheld Met on a real defect is unresolved and earns zero detection credit.

Only validated checks keep the new facts. Counterevidence becomes resolved line objects inside the stored behavior, while supporting evidence stays in its existing field. No private reasoning is requested. Reports retain the existing save eligibility and immutable SQLite representation. V4 and v5 reports have no new required fields. The dashboard and its controls are unchanged.

## Offline measurements

The [offline exercise](../benchmark/behavioral.py) uses five development fixtures from the [correctness suite](requirement-correctness.md), a deterministic full-file retrieval stub and manual answers. It checks the serialized DATA for equality except version. It uses the same statuses, reasons, findings and IDs for the paired v5 inputs, flattening contrary IDs into the v5 evidence list. No model generated these candidates. No held-out cases were selected for this experiment.

* All three correct Met, three correct Gap and two explicit unknown answers were preserved in both arms. No valid scripted answer was rejected. One case tests an equivalent inline replacement and another tests a conflict between a test assertion and a state assignment.
* Of three deliberately inconsistent variants on the first development case, two wrong Met answers and one wrong Gap passed v5. V6 escalated all three. A fourth probe invented consistent facts and passed both. The variants reuse a case and are not independent quality samples.
* Optional historical replay verifies the archived proposal file and prior audit, reconstitutes the prompt-visible catalog in memory and checks the v5 request digest and saved checks. Four separate synthetic v6 probes exercise only AC3. Correct facts plus a wrong Met were rejected. Invented matching facts plus Met were accepted. A supported Gap was accepted with a finding. Explicit uncertainty remained Unknown. The historical model supplied none of these new fields.

| Measurement on the same historical input | v5 | v6 |
|---|---:|---:|
| Instruction bytes | 1,508 | 2,821 |
| Prompt bytes | 81,572 | 82,885 |
| Four-criterion response schema bytes | 820 | 1,803 |
| Serialized request bytes | 92,817 | 95,129 |
| Output token reserve | 8,192 | 8,192 |
| Admission units | 101,009 | 103,321 |
| Remaining of 131,072 units | 30,063 | 27,751 |

Admission charges the entire UTF-8 request body, including JSON escaping, framing, schema and generation settings, plus the output reserve. The added 2,312 bytes are measured on this request. No provider token, cost or latency estimate follows. Requests over the limit are skipped intact with `PROMPT_BUDGET_EXCEEDED`. A response stopped by an output limit is unusable. Longer arrays could run out of output space. Provider compatibility and behavior require separate evaluation.

## Verification

Run from the checkout root in the existing environment. The final history command requires the previously saved, unchanged local Sandbox files. Other checks work without those artifacts.

~~~powershell
$py = '.\.venv\Scripts\python.exe'
$dir = 'test-results\phase3h5c3'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$env:REVIEWIQ_DATA = Join-Path (Get-Location) "$dir\test-data"
$env:REVIEWIQ_TEST_POSTGRES = '0'
$env:REVIEWIQ_TEST_MODEL_CPU = '0'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$env:PYTHON_DOTENV_DISABLED = '1'
& $py -B -m benchmark.behavioral
foreach ($name in 'behavioral','persistent_review','evidence_policy','review_context','correctness','persistent_benchmark') {
    & $py -B -m unittest discover -s tests -p "test_$name.py" -v
}
& $py -B -m unittest discover -s tests
& $py -B make_demo.py "$dir\demo.html"
node tests/demo.test.cjs "$dir\demo.html"
& $py -B -m benchmark.behavioral --history
git diff --check HEAD
git status --short --branch --untracked-files=all
~~~

## What remains unknown

A model can misstate the condition, invent a call, omit a contrary line, choose uncompared, misreport a complex result or cite an unrelated valid edit. Neither an ID nor matching fields establish logical relevance. No path analysis or code execution occurs. Human review is necessary for unsupported assumptions.

A future separately authorized trial should freeze the corpus and compare v5 with v6 on identical prepared inputs, model settings and budgets. Record proposed and accepted outcomes separately. Compare end-to-end defect recall, erroneous approvals, false alarms, abstentions, rejections of correct answers, evidence support, latency and actual usage. Review disagreements against source under blinded labels. Only advance a frozen candidate to the held-out split after development checks. Keep v5 as default until independent results justify a change.
