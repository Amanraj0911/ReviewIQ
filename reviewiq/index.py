"""Rank overlapping source windows with BM25 and optional local dense retrieval."""
from collections import Counter
from functools import lru_cache
import math
import os
import re


def terms(text):
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return re.findall(r"[a-z0-9]{3,}", split.lower())


def windows(sources):
    for path, body in sorted(sources.items()):
        lines = source_lines(body)
        start = 0
        while start < len(lines):
            end = start
            size = 0
            while end < min(start + 48, len(lines)):
                size += len(lines[end]) + int(end > start)
                if size > 3500:
                    break
                end += 1
            chunk = lines[start:end]
            if chunk and any(line.strip() for line in chunk):
                yield dict(path=path, start=start+1, end=end, text="\n".join(chunk))
            if end == len(lines):
                break
            # Overlap full windows. At a character boundary continue with
            # the next complete line, skipping a single oversized line.
            start = end - 12 if end - start == 48 else max(start + 1, end)


def source_lines(body):
    return body.replace("\r\n", "\n").removesuffix("\n").split("\n")


@lru_cache(maxsize=1)
def local_model(directory):
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(directory, local_files_only=True, trust_remote_code=False)


def retrieve(pr, limit=5, *, side="base"):
    docs = list(windows(pr.sources))
    if not docs:
        return []
    query = " ".join([pr.summary, *pr.criteria, *(
        p.path+" "+" ".join(s[1:] for s in p.patch.splitlines() if s.startswith("+"))
        for p in pr.files)])
    tokens = set(terms(query)) - {"public", "private", "class", "return", "var", "null", "await", "async", "static", "void", "new", "the", "and", "src", "test", "tests"}
    bags = [Counter(terms(d["path"]+" "+d["text"])) for d in docs]
    df = Counter(t for bag in bags for t in bag)
    mean = max(1, sum(b.total() for b in bags) / len(bags))

    def bm25(bag):
        norm = 1.2 * (0.25 + 0.75 * bag.total() / mean)
        return sum(math.log(1+(len(bags)-df[t]+0.5)/(df[t]+0.5))
                   * bag[t]*2.2/(bag[t]+norm) for t in sorted(tokens.intersection(bag)))

    scores = list(map(bm25, bags))
    if directory := os.getenv("EMBEDDING_MODEL_DIR"):
        model = local_model(directory)
        vectors = model.encode([query]+[d["text"] for d in docs], normalize_embeddings=True)
        dense = vectors[1:] @ vectors[0]
        # Reciprocal rank fusion combines incomparable score scales.
        combined = [0.0]*len(docs)
        for ranking in (scores, dense):
            for rank, i in enumerate(sorted(range(len(docs)), key=ranking.__getitem__, reverse=True)):
                if ranking[i] > 0:
                    combined[i] += 1/(60+rank)
        scores = combined
    best = sorted(range(len(docs)), key=scores.__getitem__, reverse=True)
    revision = pr.head if side == "head" else pr.base
    return [dict(**docs[i], id=f"S{rank+1}", side=side, revision=revision or None)
            for rank, i in enumerate(best[:limit]) if scores[i] > 0]
