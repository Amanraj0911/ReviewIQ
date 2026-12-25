"""Select complete source windows using BM25, diff locations and lexical dependency hints."""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import math
import os
import re

from .domain import HEADER, parse_patch


MAX_EXCERPTS = 5
MAX_LINES = 48
MAX_CHARS = 3500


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
            while end < min(start + MAX_LINES, len(lines)):
                size += len(lines[end]) + int(end > start)
                if size > MAX_CHARS:
                    break
                end += 1
            chunk = lines[start:end]
            if chunk and any(line.strip() for line in chunk):
                yield dict(path=path, start=start+1, end=end, text="\n".join(chunk))
            if end == len(lines):
                break
            # Overlap full windows. At a character boundary continue with
            # the next complete line, skipping a single oversized line.
            start = end - 12 if end - start == MAX_LINES else max(start + 1, end)


def source_lines(body):
    return body.replace("\r\n", "\n").removesuffix("\n").split("\n")


@lru_cache(maxsize=1)
def local_model(directory):
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(directory, local_files_only=True, trust_remote_code=False)


STOP = set("""public private static class return var null await async void new the and src test tests
    false true this for from with else not const let def function self if in or try catch throw
    protected internal final import export using string int bool none while switch case""".split())
IDENTIFIER = re.compile(r"\b[A-Za-z_]\w{1,95}\b")
CALL = re.compile(r"\b([A-Za-z_]\w{1,95})\s*\(")
DECLARATION = re.compile(
    r"\b(?:class|interface|struct|enum|record|type|def|function|func|fn)\s+([A-Za-z_]\w*)"
    r"|\b(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:function|\([^)]*\)\s*=>)"
)
TEST_PATH = re.compile(r"(?i)(?:^|[/_.-])(?:tests?|specs?)(?:[/_.-]|$)|(?:tests?|spec)\.\w+$")


def identifiers(text):
    return {word for word in IDENTIFIER.findall(text) if word.lower() not in STOP}


def calls(text):
    return {word for word in CALL.findall(text) if word.lower() not in STOP}


def declarations(line):
    """Recognize named declarations and common typed or brace-style method signatures."""
    line = line.strip()
    if line.startswith(("//", "#", "*")):
        return set()
    names = {a or b for a, b in DECLARATION.findall(line)}
    match = CALL.search(line)
    if match and match[1].lower() not in STOP:
        prefix = line[:match.start()].strip()
        if (prefix and re.fullmatch(r"[\w\s<>,?\[\]:]+", prefix)
                and not set(prefix.split()).intersection({"return", "throw", "new", "await", "if"})):
            names.add(match[1])
        elif not prefix and re.search(r"\)\s*\{", line):
            names.add(match[1])
    return names


@dataclass
class Query:
    text: str
    targets: dict[str, set[int]]
    modified: set[str]
    removed: set[str]
    removed_calls: set[str]
    methods: set[str]


def query_signals(pr, files):
    """Use parsed source rows, including the function suffix of each hunk header."""
    parts = [pr.summary, pr.description, *pr.criteria]
    modified, removed, removed_calls, methods = set(), set(), set(), set()
    targets = {}
    for file in files:
        path = file["path"]
        parts.append(path)
        positions = targets[path] = set()
        deletions = set()
        for row in file["rows"]:
            kind, text = row["kind"], row["text"]
            if kind == "hunk":
                header = HEADER.fullmatch(text)
                # A zero-length proposed range starts just after the stated line.
                next_line = int(header[3]) + int(header[4] == "0")
                text = text.split("@@", 2)[2].strip()
                methods.update(declarations(text) or calls(text))
            elif kind == "del":
                deletions.add(next_line)
                removed.update(identifiers(text))
                removed_calls.update(calls(text))
            else:
                next_line = row["new"] + 1
                if kind == "add":
                    positions.add(row["new"])
                    methods.update(declarations(text))
            if kind != "same":
                modified.update(identifiers(text))
            parts.append(text)
        # A trailing removal has no following row. Only deletion boundaries
        # may move to the previous line, never an out-of-range addition.
        if deletions and path in pr.sources:
            length = len(source_lines(pr.sources[path]))
            if length+1 in deletions:
                deletions.remove(length+1)
                deletions.add(length)
        positions.update(deletions)
    return Query(" ".join(parts), targets, modified, removed, removed_calls, methods)


def focused_window(lines, target, method):
    """Include a nearby enclosing signature if it and the change fit together."""
    start = end = target
    size = len(lines[target])
    if size > MAX_CHARS:
        return None
    while end - start + 1 < MAX_LINES:
        left = start > 0 and size + 1 + len(lines[start-1]) <= MAX_CHARS
        right = end+1 < len(lines) and size + 1 + len(lines[end+1]) <= MAX_CHARS
        if left and (not right or start > method or target-start <= end-target):
            start -= 1
            size += 1 + len(lines[start])
        elif right:
            end += 1
            size += 1 + len(lines[end])
        else:
            break
    return start+1, end+1


def changed_windows(pr, targets, methods):
    """Map additions and deletion boundaries to proposed lines only."""
    focused = {}
    for path, positions in targets.items():
        if path not in pr.sources or not positions:
            continue
        lines = source_lines(pr.sources[path])
        covered = 0
        for line in sorted(positions):
            if line <= covered or not 1 <= line <= len(lines):
                continue
            target = line-1
            method = target
            for i in range(target, max(-1, target-MAX_LINES), -1):
                if len(lines[i]) > MAX_CHARS:
                    break
                names = declarations(lines[i])
                if names:
                    methods.update(names)
                    method = i
                    break
            bounds = focused_window(lines, target, method)
            if bounds:
                start, covered = bounds
                text = "\n".join(lines[start-1:covered])
                if text.strip():
                    focused[path, start, covered] = dict(path=path, start=start, end=covered, text=text)
    return focused


def bm25_scorer(docs, tokenize=terms):
    """Build a reusable raw scorer over a nonempty path and text corpus."""
    bags = [Counter(tokenize(d["path"]+" "+d["text"])) for d in docs]
    df = Counter(t for bag in bags for t in bag)
    mean = sum(b.total() for b in bags) / len(bags) or 1
    norms = [1.2 * (0.25 + 0.75 * bag.total() / mean) for bag in bags]

    def scores(text):
        tokens = set(tokenize(text)) - STOP
        return [sum(math.log(1+(len(bags)-df[t]+0.5)/(df[t]+0.5))
                    * bag[t]*2.2/(bag[t]+norm) for t in sorted(tokens.intersection(bag)))
                for bag, norm in zip(bags, norms)]

    return scores


def lexical_scores(docs, query, criteria):
    """Reuse one BM25 corpus for the global query and each individual requirement."""
    scores = bm25_scorer(docs)
    combined = scores(query)
    if directory := os.getenv("EMBEDDING_MODEL_DIR"):
        model = local_model(directory)
        vectors = model.encode([query]+[d["text"] for d in docs], normalize_embeddings=True)
        dense = vectors[1:] @ vectors[0]
        lexical = combined
        combined = [0.0]*len(docs)
        for ranking in (lexical, dense):
            for rank, i in enumerate(sorted(range(len(docs)), key=ranking.__getitem__, reverse=True)):
                if ranking[i] > 0:
                    combined[i] += 1/(60+rank)
    peak = max(combined) or 1
    matches = [[] for _ in docs]
    for cid, criterion in enumerate(criteria, 1):
        relevance = scores(criterion)
        best = max(relevance)
        # Only strong candidates compete for the coverage bonus.
        for i, value in enumerate(relevance):
            if value and value >= 0.8 * best:
                matches[i].append(cid)
    return [value/peak for value in combined], matches


def location(doc):
    return doc["path"], doc["start"], doc["end"]


def rank_candidates(docs, query, criteria, focused):
    scores, matches = lexical_scores(docs, query.text, criteria)
    for doc, lexical, cids in zip(docs, scores, matches):
        path, start, end = location(doc)
        text = doc["text"]
        hits = query.targets.get(path, set()).intersection(range(start, end+1))
        symbols = identifiers(text)
        defined = set()
        for line in text.split("\n"):
            defined.update(declarations(line))
        reasons = []
        score = 3 * lexical
        if lexical:
            reasons.append("query_match")
        if hits:
            reasons.append("changed_source")
            if location(doc) in focused:
                score += 2
        if query.removed_calls & defined:
            score += 9
            reasons.append("removed_call_definition")
        elif query.removed & defined:
            score += 5
            reasons.append("removed_identifier_declaration")
        elif query.removed & symbols:
            score += 1
            reasons.append("removed_identifier_match")
        if (query.methods & calls(text)) - defined:
            score += 7
            reasons.append("likely_caller")
        if query.modified & defined:
            score += 2
            reasons.append("likely_declaration")
        if query.modified & symbols:
            score += min(1, len(query.modified & symbols) / 3)
            reasons.append("identifier_match")
        if cids:
            reasons.append("criterion_match")
        test = bool(TEST_PATH.search(path))
        if test:
            score *= 0.8
            reasons.append("test_context")
        if score or hits or cids:
            yield dict(doc=doc, score=score, hits=hits, criteria=cids, reasons=reasons, test=test)


def select(candidates, limit):
    """Reserve one window per changed file, then greedily reward new coverage."""
    chosen, used, covered = [], {}, set()
    while candidates and len(chosen) < limit:
        best, best_key = None, None
        for candidate in candidates:
            doc = candidate["doc"]
            path, start, end = location(doc)
            prior = used.get(path, [])
            if prior and candidate["test"]:
                continue
            if any(start <= right and end >= left for left, right in prior):
                continue
            if not candidate["hits"] and any(x["doc"]["text"] == doc["text"] for x in chosen):
                continue
            new = set(candidate["criteria"]) - covered
            score = candidate["score"] + 3 * min(len(new), 2)
            if prior:
                score -= 4
            if candidate["hits"]:
                score += 4
            # Stable path and line order breaks ties independent of snapshot order.
            reserve = bool(candidate["hits"]) and not prior
            key = (not reserve, reserve and candidate["test"],
                   -len(candidate["hits"]) if reserve else 0, -score, path, start, end)
            if best_key is None or key < best_key:
                best_key, best = key, candidate
        if best is None:
            break
        path, start, end = location(best["doc"])
        if set(best["criteria"]) - covered:
            best["reasons"].append("new_criterion_coverage")
        covered.update(best["criteria"])
        used.setdefault(path, []).append((start, end))
        chosen.append(best)
    return chosen


def retrieve(pr, limit=MAX_EXCERPTS, *, side="base", files=None, warnings=None, diagnostics=None):
    files = files if files is not None else [parse_patch(p) for p in pr.files]
    query = query_signals(pr, files)
    if side != "head":
        query.targets.clear()
    targets = query.targets
    focused = changed_windows(pr, targets, query.methods)
    pool = {location(doc):doc for doc in windows(pr.sources)}
    pool.update(focused)
    chosen = []
    if pool:
        candidates = list(rank_candidates(list(pool.values()), query, pr.criteria, focused))
        chosen = select(candidates, min(limit, MAX_EXCERPTS))
    revision = pr.head if side == "head" else pr.base
    result = [dict(**c["doc"], id=f"S{i}", side=side, revision=revision or None)
              for i, c in enumerate(chosen, 1)]
    if warnings is not None:
        missing = targets.keys() - pr.sources.keys()
        if missing:
            warnings.append(f"Proposed source unavailable for {len(missing)} changed file(s).")
        for c in chosen:
            if c["hits"]:
                targets[c["doc"]["path"]].difference_update(c["hits"])
        partial = sum(bool(targets[path]) for path in targets.keys() & pr.sources.keys())
        if partial:
            warnings.append(f"Changed context incomplete for {partial} file(s) within excerpt and line limits.")
    if diagnostics is not None:
        diagnostics["retrieval"] = dict(
            strategy="dependency-aware-v1", characters=sum(len(d["text"]) for d in result),
            selections=[dict(id=doc["id"], reasons=c["reasons"], criteria=c["criteria"])
                        for doc, c in zip(result, chosen)])
    return result
