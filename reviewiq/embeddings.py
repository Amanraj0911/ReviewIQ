"""Optional local inference. Importing this module requires no ML packages."""
from dataclasses import dataclass
import math
import os
from pathlib import Path
from time import perf_counter
from typing import Protocol

from .model_files import MODEL, REVISION, DIMENSIONS, FILES, verify


class EmbeddingError(ValueError):
    pass


@dataclass(frozen=True)
class Identity:
    name: str
    revision: str
    dimensions: int
    tokenizer: str
    config: dict


class Provider(Protocol):
    @property
    def identity(self) -> Identity: ...
    def count(self, text: str) -> int: ...
    def encode(self, texts: list[str]) -> list[list[float]]: ...


def normalized(vector, dimensions):
    if len(vector) != dimensions or any(type(x) not in (float, int) for x in vector):
        raise EmbeddingError("Invalid embedding shape.")
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm <= 0:
        raise EmbeddingError("Invalid embedding norm.")
    return [x / norm for x in vector]


class LocalProvider:
    def __init__(self, directory, device="auto", batch_size=8, maximum=512):
        if device not in ("auto", "cuda", "cpu") or not 1 <= batch_size <= 64 or not 1 <= maximum <= 512:
            raise EmbeddingError("Invalid embedding configuration.")
        self.directory = Path(directory)
        self.requested = device
        self.batch_size = batch_size
        self.maximum = maximum
        self.events = []
        self.load_seconds = self.encode_seconds = 0.0
        self._identity = None

    @classmethod
    def configured(cls, maximum):
        directory = os.getenv("REVIEWIQ_KB_MODEL_DIR") or os.getenv("EMBEDDING_MODEL_DIR")
        if not directory:
            raise EmbeddingError("Local model directory is not configured.")
        return cls(directory, os.getenv("REVIEWIQ_EMBED_DEVICE", "auto"),
                   int(os.getenv("REVIEWIQ_EMBED_BATCH", "8")), maximum)

    def _device_session(self, ort, graph, options):
        def create(device):
            name = "CUDAExecutionProvider" if device == "cuda" else "CPUExecutionProvider"
            if name not in ort.get_available_providers():
                raise EmbeddingError("Requested execution provider unavailable.")
            if device == "cuda" and os.name == "nt":
                ort.preload_dlls()
            session = ort.InferenceSession(str(graph), sess_options=options, providers=[name])
            session.disable_fallback()
            if session.get_providers()[0] != name:
                raise EmbeddingError("Execution provider failed to initialize.")
            return session, device

        if self.requested == "cpu":
            return create("cpu")
        try:
            return create("cuda")
        except Exception:
            if self.requested == "cuda":
                raise EmbeddingError("Explicit CUDA initialization failed.") from None
            self.events.append("auto_selected_cpu")
            return create("cpu")

    @property
    def identity(self):
        if self._identity is None:
            start = perf_counter()
            try:
                import numpy as np
                import onnxruntime as ort
                import tokenizers
                for filename in FILES:
                    verify(self.directory / filename, filename)
                self.np = np
                tokenizer = tokenizers.Tokenizer.from_file(str(self.directory / "tokenizer.json"))
                tokenizer.truncation = None
                tokenizer.padding = None
                self.tokenizer = tokenizer.compile()
                self.pad = self.tokenizer.token_to_id("<pad>")
                options = ort.SessionOptions()
                options.log_severity_level = 4
                self.session, device = self._device_session(ort, self.directory / "onnx/model.onnx", options)
                self.inputs = {node.name for node in self.session.get_inputs()}
                if (self.pad is None or not {"input_ids","attention_mask"} <= self.inputs or
                        self.inputs - {"input_ids","attention_mask","token_type_ids"} or
                        "last_hidden_state" not in {out.name for out in self.session.get_outputs()}):
                    raise EmbeddingError("Unsupported graph or tokenizer contract.")
                tokenizer_id = FILES["tokenizer.json"][1] + "/" + tokenizers.__version__
                self._identity = Identity(MODEL, REVISION, DIMENSIONS, tokenizer_id, dict(
                    graph_sha256=FILES["onnx/model.onnx"][1], tokenizer=tokenizer_id,
                    pooling="attention-mask-mean-fp32", normalization="L2", prefix="",
                    preprocessing="canonical-lines-v1", device=device, ort=ort.__version__, numpy=np.__version__))
            except EmbeddingError:
                raise
            except Exception:
                raise EmbeddingError("Local runtime or pinned model unavailable.") from None
            self.load_seconds = perf_counter() - start
        return self._identity

    def count(self, text):
        _ = self.identity
        try:
            return len(self.tokenizer.encode(text, add_special_tokens=True).ids)
        except Exception:
            raise EmbeddingError("Local tokenization failed.") from None

    def _batch(self, texts):
        np = self.np
        enc = self.tokenizer.encode_batch(texts, add_special_tokens=True)
        width = max(len(e.ids) for e in enc)
        if width > self.maximum:
            raise EmbeddingError("Input exceeds model token budget.")
        ids = np.full((len(enc), width), self.pad, dtype=np.int64)
        mask = np.zeros_like(ids)
        types = np.zeros_like(ids)
        for i, e in enumerate(enc):
            n = len(e.ids)
            ids[i, :n], mask[i, :n], types[i, :n] = e.ids, 1, e.type_ids
        feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": types}
        states, = self.session.run(["last_hidden_state"], {k:feed[k] for k in self.inputs})
        if states.shape != (len(enc), width, DIMENSIONS):
            raise EmbeddingError("Invalid model output shape.")
        pooled = (states * mask.astype(np.float32)[:,:,None]).sum(axis=1) / mask.sum(axis=1)[:,None]
        return [normalized(row.tolist(), DIMENSIONS) for row in pooled]

    def encode(self, texts):
        identity = self.identity
        offset, size, vectors = 0, self.batch_size, []
        start = perf_counter()
        try:
            while offset < len(texts):
                batch = texts[offset:offset+size]
                try:
                    vectors.extend(self._batch(batch))
                except EmbeddingError:
                    raise
                except Exception as error:
                    message = str(error).lower()
                    oom = any(term in message for term in ("out of memory", "failed to allocate", "cudamalloc"))
                    if identity.config["device"] == "cuda" and oom and len(batch) > 1:
                        size = max(1, len(batch)//2)
                        self.events.append(f"cuda_oom_batch_{size}")
                        self.batch_size = size
                        continue
                    raise EmbeddingError("Local inference exhausted memory." if oom else "Local inference failed.") from None
                offset += len(batch)
        finally:
            self.encode_seconds += perf_counter() - start
        return vectors
