"""Frozen lexical baseline from the pre-2D retriever."""
import math
from collections import Counter

from reviewiq.index import terms, windows


def legacy_bm25(pr, limit=5):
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
    best = sorted(range(len(docs)), key=scores.__getitem__, reverse=True)
    revision = pr.head
    return [dict(**docs[i], id=f"S{rank+1}", side="head", revision=revision or None)
            for rank, i in enumerate(best[:limit]) if scores[i] > 0]
