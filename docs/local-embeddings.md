# Local chunking and embedding generation

Phase 3C processes one explicitly supplied text snapshot. A separate CLI seals immutable sources, chunks them, runs a local inference provider, writes vectors and records coverage. It makes no provider requests. The dashboard and benchmark continue to use their existing retrievers.

## Model and runtime

ReviewIQ uses the publisher's full-precision ONNX export of `jinaai/jina-embeddings-v2-base-code`, revision `516f4baf13dec4ddddda8631e019b5737c8bc250`. The Apache-2.0 model has 161 million parameters, 768 output dimensions and an advertised 8,192-token context. Its training languages include C#, Python, JavaScript and TypeScript. Phase 3C caps an individual input at 512 model tokens. See the [model card](https://huggingface.co/jinaai/jina-embeddings-v2-base-code) and [pinned artifact listing](https://huggingface.co/jinaai/jina-embeddings-v2-base-code/tree/516f4baf13dec4ddddda8631e019b5737c8bc250).

The publisher's Transformers recipe loads custom JinaBert Python from a second repository. Safetensors protects the weight serialization but does not remove that code dependency. ReviewIQ loads the pinned ONNX graph and tokenizer JSON directly. It executes no downloaded Python, enables no custom operator libraries, and reads no pickle or PyTorch checkpoint. Both artifacts are verified by size and SHA-256 before loading. During development the tokenizer was also matched to the pinned Git blob identity. Explicit provisioning uses public HTTPS. Inference opens local files only.

ONNX Runtime runs an inference graph without gradients. The Rust tokenizer counts the exact input including special tokens, with padding and truncation disabled. There is no input prefix. Batches use right padding, mask-aware mean pooling and L2 normalization. Model registration includes graph and tokenizer digests, revision, dimensions, runtime versions, device, pooling, normalization and preprocessing. Floating-point results can vary with hardware and batching.

### Windows CPU setup

The approved setup uses a separate Python 3.12 virtual environment. In PowerShell at the repository root:

~~~powershell
py -3.12 -m venv .venv-embedding-cpu
.\.venv-embedding-cpu\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt -r requirements-embedding-cpu.txt
.\.venv-embedding-cpu\Scripts\python.exe -m reviewiq.model_files models/jina-v2-code
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path models/jina-v2-code).Path
$env:REVIEWIQ_EMBED_DEVICE = 'cpu'
~~~

The provisioner verifies existing files and has no implicit download fallback during inference. For an interrupted download rerun the provisioner. For a digest failure move the incorrect artifact out of the model directory and provision again. Copy these two verified files and the installed runtime to an offline environment if needed.

| CPU provisioning item | Published download size |
| --- | ---: |
| ONNX graph and tokenizer | 641,517,466 + 2,561,316 bytes |
| Windows ONNX Runtime 1.32.0 wheel | 16.7 MB |
| Windows Tokenizers 1.0.0 wheel | 1.84 MB |
| Windows NumPy 2.5.5 wheel | 12.58 MB |

Allow about 3 GB of free disk space for the CPU setup including transient files, and initially budget 2–4 GB of system RAM. Those are planning estimates. Package dependencies and pip caches add to the listed downloads. Model files and the embedding environments are ignored by Git. Wheel availability is documented on [ONNX Runtime PyPI](https://pypi.org/project/onnxruntime/1.32.0/), [Tokenizers PyPI](https://pypi.org/project/tokenizers/1.0.0/) and [NumPy PyPI](https://pypi.org/project/numpy/2.5.5/).

### Optional Windows CUDA setup

The proposed PyPI ONNX Runtime GPU build uses CUDA 13 and cuDNN 9. The supplied driver 537.70 reports CUDA 12.2 compatibility and requires updating for this build. Python 3.12 is supported by PyTorch on Windows as well, but this ONNX path has no dependency on torch, Transformers or Sentence Transformers. No system CUDA SDK is needed for the CPU installation. See the [CUDA provider matrix and DLL-loading guidance](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html), [NVIDIA driver compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/latest/minor-version-compatibility.html) and [PyTorch Windows support](https://pytorch.org/get-started/locally/).

After separate approval for the driver change, select GeForce → GeForce RTX 30 Series (Notebooks) → GeForce RTX 3060 Laptop GPU → Windows 11 64-bit on [NVIDIA Driver Downloads](https://www.nvidia.com/en-us/drivers/). Install a current compatible notebook Studio or Game Ready driver, using the laptop manufacturer's supported driver where required. Reboot, run `nvidia-smi` and confirm the driver supports the CUDA 13 runtime you install. The driver-reported CUDA number is a compatibility ceiling.

After separate approval for GPU downloads, create a **different** environment, reusing the verified model directory:

~~~powershell
py -3.12 -m venv .venv-embedding-cuda
.\.venv-embedding-cuda\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt -r requirements-embedding-cuda.txt
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path models/jina-v2-code).Path
$env:REVIEWIQ_EMBED_DEVICE = 'cuda'
~~~

The GPU wheel is about 158 MB. The separately resolved NVIDIA libraries add hundreds of MB. Allow several GB of additional disk space for the environment and wheel cache. Actual VRAM use depends on the input lengths and batch size. On a 6 GB card start with the default 8 and reduce if necessary. The loader preloads runtime DLLs and verifies that CUDA is the first active execution provider. In `auto` mode, unavailable CUDA selects CPU and records `auto_selected_cpu`. Explicit CUDA initialization fails if the provider is unavailable. A GPU allocation failure halves the failing batch and records the new size. A single-item failure stops processing and rolls back embedding writes. CPU mode is available explicitly for a separate run.

## Chunking, coverage and persistence

Chunking strategy `lines-v1` includes the tokenizer identity and the target, maximum and overlap settings. Defaults are 384/512/64 tokens. Each candidate is tokenized with its specials. Whole-line overlap is a target and may shrink to make progress. The scanner favors declarations and blank boundaries near the target; unrecognized files use the same deterministic line scan. A 128-line window bounds work on whitespace-heavy files. This is a lexical heuristic, so a large logical block may span chunks.

The original source bytes as represented by UTF-8 text remain in `source_files`, including CRLF. Each chunk uses the existing evidence convention: one-based inclusive coordinates, CRLF represented as LF in the chunk, and exact parent-line comparison. Empty and whitespace-only files produce zero chunks and are listed by index. A single over-limit line is omitted in full and reported by absolute line number. Processing continues with the next line. An exclusion prevents the coverage marker. File indices in reports are zero-based and refer to sorted Git paths.

The CLI accepts up to 32 files, 128 KiB of UTF-8 text per file, 512 KiB total, 8,192 input lines by newline count and 2,048 chunks. First, a transaction seals the file manifest or compares it to an existing sealed revision. A second transaction holds the revision lock during bounded local inference and commits chunks, vectors and the coverage marker together. Concurrent workers on the same revision serialize. An existing active source run requires explicit resolution through the Phase 3B lifecycle.

Migration `002_embedding_coverage.sql` adds one marker per revision, strategy and model. `KnowledgeStore.embedding_ready(revision_id, strategy, model_id)` checks the source seal, marker, and current positive chunk/vector counts. A source seal alone, a completely blank snapshot or any oversized-line exclusion is insufficient. A failed inference transaction leaves no partial new vectors. Previously committed data for other configurations remains usable. On repeat, the processor checks the source manifest and verified coverage; existing embeddings can also be reused within the same revision and configuration. No cross-repository cache participates. Administrative SQL bypasses these writer guarantees.

## Run on an explicit snapshot

Before processing in your own database, verify the database target locally and explicitly apply migration 002 with `.\.venv\Scripts\python.exe -m reviewiq.migrate`. An existing Phase 3B database should apply one migration. The following example is a synthetic manifest. Supply the authoritative repository ID, full SHA and complete file list for any later use.

~~~json
{"external_id":72,"owner":"fictional","name":"metrics","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","files":[{"path":"counter.py","content":"def increment(x):\n    return x + 1\n"}]}
~~~

Save this as a private local file, for example under ignored `.data/`. Running the following command explicitly writes to the configured database:

~~~powershell
.\.venv-embedding-cpu\Scripts\python.exe -m reviewiq.embed_snapshot .data/snapshot.json
~~~

Set `REVIEWIQ_KB_MODEL_DIR` for this CLI. If empty, it consults the existing `EMBEDDING_MODEL_DIR`; that variable also controls the dashboard's separate Sentence Transformers integration. Keeping the Phase 3C directory in the dedicated variable preserves the dashboard configuration. Other knobs are `REVIEWIQ_EMBED_DEVICE` (auto/cpu/cuda), `REVIEWIQ_EMBED_BATCH` (1–64), `REVIEWIQ_CHUNK_TARGET`, `REVIEWIQ_CHUNK_MAX` (up to 512) and `REVIEWIQ_CHUNK_OVERLAP` (below target). The report contains IDs, counts, exclusions, device, fallback events and durations. Exit codes are 0 for ready, 2 for incomplete coverage and 1 for failure. Reports omit source text. Local database contents and manifests are plaintext.

## Isolated verification

Ordinary Python discovery uses fake providers and skips Docker tests by default. For real CPU verification use the CPU environment and prepared model:

~~~powershell
$env:REVIEWIQ_TEST_POSTGRES = '1'
$env:REVIEWIQ_TEST_MODEL_CPU = '1'
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path models/jina-v2-code).Path
try {
    .\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -v
} finally {
    Remove-Item Env:REVIEWIQ_TEST_MODEL_CPU, Env:REVIEWIQ_TEST_POSTGRES
}
~~~

For a separately provisioned CUDA environment, substitute `.venv-embedding-cuda` and `REVIEWIQ_TEST_MODEL_CUDA` for their CPU counterparts. The tests use isolated Docker projects, synthetic inputs and generated credentials. They verify persisted vector norms, repeat processing and device selection. CUDA testing samples process GPU memory via `nvidia-smi` when available; Windows drivers can report it as unavailable. A smoke test establishes functional inference and persistence. Retrieval quality requires a separate evaluation.

### Observed Phase 3C checkpoint

On Windows with the CPU packages above, a Python and a TypeScript fixture produced two 768-dimensional vectors. The isolated database returned norms of 0.9999999999 and 1.0000000017. A repeat generated zero vectors. Model initialization, including artifact verification, took 4.830 seconds. Encoding both short chunks took 0.029 seconds, excluding database work. These are single-run timings. CUDA execution and GPU memory usage were unmeasured. The verified artifacts and separate CPU environment occupied approximately 644 MB and 184 MB respectively, excluding pip caches.
