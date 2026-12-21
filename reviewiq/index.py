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
        lines = body.splitlines()
        for start in range(0, len(lines), 36):
            chunk = lines[start:start+48]
            if chunk and any(line.strip() for line in chunk):
                text = "\n".join(chunk)[:3500]
                yield dict(path=path, start=start+1, end=start+len(text.splitlines()), text=text)
            if start+48 >= len(lines):
                break


@lru_cache(maxsize=1)
def local_model(directory):
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(directory, local_files_only=True, trust_remote_code=False)


def retrieve(pr, limit=5):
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
    return [dict(**docs[i], id=f"S{rank+1}") for rank, i in enumerate(best[:limit]) if scores[i] > 0]
