# Minimum synthetic development screening

**Both single-use approvals have been exhausted.** Keep the original and continuation claim directories intact. The screen does not promote a configuration. Its [controlled evaluation protocol](controlled-evaluation.md) keeps the production control at A.

## Offline verification

From the repository root in PowerShell, use the normal Python environment. No credentials, tokenizer, network access or running database are needed for these screening checks.

```powershell
$env:REVIEWIQ_TEST_POSTGRES = '0'
$env:REVIEWIQ_TEST_MODEL_CPU = '0'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$env:REVIEWIQ_DATA = Join-Path (Get-Location) 'test-results\phase3h5c6b-final-audit\test-data'
$env:EMBEDDING_MODEL_DIR = ''
$env:PYTHON_DOTENV_DISABLED = '1'
.\.venv\Scripts\python.exe -B -m benchmark.screening.audit
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_screening*.py'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*continuation.py'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_controlled.py
```

The input-only audit writes `test-results/phase3h5c6b-final-audit/feasibility.json`. It reconstructs the frozen synthetic request catalogs for 16 development cases and four supplemental challenges. It uses the development inventory after the existing suite integrity check. It never prepares or scores held-out requests. No recorded answer is needed.

Archive-dependent tests skip by default even if local records exist. On the original machine only, set `$env:REVIEWIQ_TEST_ARCHIVES = '1'` before unittest discovery to require the complete Sandbox and minimum screening archives. Set it back to `'0'` afterwards. Missing or inconsistent inputs should fail that explicit replay. This switch does not authorize generation.

On the original machine with the complete private archives, the following commands reproduce the historical checks.

```powershell
.\.venv\Scripts\python.exe -B -m benchmark.screening inspect
.\.venv\Scripts\python.exe -B -m benchmark.live_continuation inspect
.\.venv\Scripts\python.exe -B -m benchmark.screening.audit --archive
```

The first command reports the original two attempts only. The second verifies the closed child journal and saved combined JSON against their SHA-256 hashes, reads both journals, checks the saved delivery states against response validation and reproduces the combined result. It does not replace the archived report. The third adds the originally submitted citations to a separate `feasibility-recorded.json`. Each observed response stays bound to its own arm and request identity.

The default screening preparation command prints a preview once a claim exists. Repeating it with a different tokenizer flag previously risked changing the proposal file hash. The historical offline rehearsal uses isolated mock HTTP and temporary storage. Its mixed scripted output is unsuitable for promotion or model comparison.

## Reading feasibility

Each labeled evidence alternative is a set of distinct (side, path, line) coordinates. Spans include both endpoints. Count an overlap only once within an alternative. Different alternatives are independent options. The response budget is five distinct references per criterion. For V6 this includes both primary and contrary evidence.

- `fits_cap` checks the minimum number of line IDs for a complete alternative.
- `unavailable` lists required lines missing from that arm's issued catalog.
- `reachable` requires at least one complete alternative that fits and is visible. It measures coordinate feasibility. Extra provenance requirements for a claimed V6 change can further constrain a particular answer.
- `visible_uncited` lists visible target lines absent from the submitted references. It is null for unobserved arms. An explicit Unknown must omit citations. A rejected response can still contain submitted references.
- `decisive_truth` distinguishes Met and Gap targets from Unverified. The frozen completeness denominator includes only decisive answers on decisive targets. An Unverified label can identify lines illustrating uncertainty without permitting a citation on a correct Unknown response.

All 27 development coordinate targets fit and are visible to A and C. These arms select identical development source coordinates. Ten of sixteen pairs have identical serialized bodies. Only classifications and reference IDs change on the other six. The supplemental challenges are the available tests of source selection.

| Challenge | Unique lines per criterion | Required lines unavailable to A | Required lines unavailable to C |
|---|---|---|---|
| supp-01 | 4, 5, 7 | 3, 4, 3 | 0, 0, 0 |
| supp-02 | 2, 1 | 2, 0 | 0, 0 |
| supp-03 | 9, 5 | 3, 3 | 0, 0 |
| supp-04 | 5, 1 | 2, 0 | 0, 0 |

The seven-line retry target and nine-line equivalent replacement target cannot receive complete citation credit under the five-reference cap. Preserve the original measurements. A future study should predeclare how to interpret unattainable coverage and have reviewers independently assess behavioral support.

## Experiment boundaries

The original minimum run used synthetic inputs with scripted Semantic Top-K 5 candidates, `gemini-3.5-flash-lite`, an 8,192-token output cap and one attempt per unique body. A used V5 with rows and existing allocation. B grouped that evidence, C used adaptive allocation with rows, and E used V6 with rows and existing allocation. The experiment did not measure live retrieval. Ground truth and independent judgments remain local.

The original runner stopped on a criterion rejection at position 2. A separate authorization covered positions 3–12. The narrow continuation amendment allowed a structured response containing only change-provenance rejections to be preserved before advancing. The historical scorer still counted each rejection. The last response triggered the stop rule for insufficient evidence. All twelve requests returned, but only eight passed every assessment check. Keep the cohorts separate and treat all comparisons as descriptive. Completed-parent reuse, candidate selection and held-out evaluation are blocked.

Both journals use exclusive directory creation and durable SQLite transactions. A reservation precedes handoff. A dispatching row counts as an attempt even if the process stopped before receiving a response. The child budget includes the parent charges. The frozen USD 0.30 ceiling was evaluated using one input unit per request byte and the full output allowance at USD 0.30 and USD 2.50 per million units respectively. This is a local safeguard. Actual billing was unavailable.

Keep every journal, lock, raw response and private report outside Git. The archived experiment code assumes a trusted operator and intact local files. Local claims cannot prevent a person from launching a different checkout. A fingerprint identifies approved terms and is never proof of current consent. The credential reader belongs solely to the live path. Never copy a credential, actual response, request header or local archive into a test fixture. Preserve incomplete claims and avoid retries, fallback, repair or duplicate submission. Any future evaluation requires separate authorization and its own reviewed design.
