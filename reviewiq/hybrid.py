"""Fuse BM25, exact cosine and lexical dependency rankings for one embedded revision."""
from dataclasses import asdict, dataclass
import math
from time import perf_counter

from . import semantic
from .chunking import Budget
from .embeddings import Provider
from .index import IDENTIFIER, bm25_scorer, calls, declarations, identifiers, terms
from .knowledge import KnowledgeError, content_bytes, git_path, transaction
from .postgres import DatabaseConfig, DatabaseUnavailable


@dataclass(frozen=True)
class Ranking:
    top_k: int = 5
    depth: int = 20
    constant: int = 60
    lexical: float = 1.0
    semantic: float = 1.0
    dependency: float = 1.0

    def __post_init__(self):
        for name, limit in (("top_k", semantic.MAX_TOP_K), ("depth", 200), ("constant", 1000)):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= limit:
                raise KnowledgeError(f"Expected {name} between 1 and {limit}.")
        for weight in self.weights.values():
            if type(weight) not in (int, float) or not (weight == 0 or 1e-6 <= weight <= 1000):
                raise KnowledgeError("Expected a zero weight or a weight between 0.000001 and 1000.")
        if not any(self.weights.values()):
            raise KnowledgeError("Enable at least one retrieval branch.")

    @property
    def weights(self):
        return dict(lexical=self.lexical, semantic=self.semantic, dependency=self.dependency)


def _location(chunk):
    return chunk["path"], chunk["start_line"], chunk["end_line"], chunk["chunk_id"]


def fuse(corpus, rankings, ranking=Ranking()):
    """Fuse ordered branches of {chunk_id, score, ...} against one verified chunk map."""
    branches = {}
    evidence = {}
    for name, weight in ranking.weights.items():
        if not weight:
            continue
        if name not in rankings:
            raise KnowledgeError(f"Missing enabled {name} ranking.")
        entries = []
        seen = set()
        for candidate in rankings[name]:
            key = candidate["chunk_id"]
            if key in seen:
                continue
            if key not in corpus or corpus[key]["chunk_id"] != key:
                raise KnowledgeError("Candidate outside the selected corpus.")
            if not math.isfinite(candidate["score"]):
                raise KnowledgeError(f"Invalid {name} score.")
            seen.add(key)
            rank = len(entries) + 1
            contribution = weight / (ranking.constant + rank)
            details = dict(rank=rank, score=candidate["score"], contribution=contribution)
            if "matches" in candidate:
                details["matches"] = candidate["matches"]
            evidence.setdefault(key, {})[name] = details
            entries.append(dict(chunk_id=key, path=corpus[key]["path"], **details))
            if rank == ranking.depth:
                break
        branches[name] = entries

    results = []
    for key, signals in evidence.items():
        score = math.fsum(signal["contribution"] for signal in signals.values())
        results.append(dict(**corpus[key], fused_score=score, branches=signals))
    results.sort(key=lambda hit: (-hit["fused_score"], _location(hit)))
    return branches, [dict(rank=i, **hit) for i, hit in enumerate(results[:ranking.top_k], 1)]


def _code_terms(text):
    """Keep compound identifiers alongside their components, without doubling simple words."""
    tokens = terms(text)
    for word in IDENTIFIER.findall(text):
        if terms(word) != [word.lower()]:
            tokens.append(word.lower())
    return tokens


def lexical_candidates(chunks, query):
    if not chunks:
        return []
    scores = bm25_scorer(chunks, _code_terms)(query)
    return [dict(chunk_id=chunk["chunk_id"], score=score)
            for chunk, score in zip(chunks, scores) if score > 0]


def _symbols(text):
    defined = set()
    invoked = set()
    for line in text.splitlines():
        if line.lstrip().startswith(("#", "//", "*")):
            continue
        names = declarations(line)
        defined.update(names)
        invoked.update(calls(line) - names)
    return defined, invoked


def dependency_candidates(chunks, query, seed_path):
    """Use observed declarations as anchors for exact, case-sensitive name matches."""
    symbols = {chunk["chunk_id"]: _symbols(chunk["text"]) for chunk in chunks}
    known = set()
    seed_definitions = set()
    seed_calls = set()
    for chunk in chunks:
        defined, invoked = symbols[chunk["chunk_id"]]
        known.update(defined)
        if chunk["path"] == seed_path:
            seed_definitions.update(defined)
            seed_calls.update(invoked)
    named = identifiers(query) & known
    candidates = []
    for chunk in chunks:
        defined, invoked = symbols[chunk["chunk_id"]]
        anchors = named.copy()
        matches = {}
        if chunk["path"] != seed_path:
            anchors.update(seed_definitions)
            if targets := defined & seed_calls:
                matches["seed_call_definition"] = sorted(targets)
        if callers := (invoked & anchors) - defined:
            matches["likely_caller"] = sorted(callers)
        if declarations_found := defined & named:
            matches["query_declaration"] = sorted(declarations_found)
        if references := (identifiers(chunk["text"]) & anchors) - defined - invoked:
            matches["identifier_reference"] = sorted(references)
        if matches:
            points = {"seed_call_definition": 9, "likely_caller": 7,
                      "query_declaration": 2, "identifier_reference": 1}
            score = sum(points[reason] for reason in matches)
            candidates.append(dict(chunk_id=chunk["chunk_id"], score=score, matches=matches))
    return candidates


def search(config: DatabaseConfig, provider: Provider, external_id: int, sha: str, query: str,
           *, budget=Budget(), ranking=Ranking(), path=None, seed_path=None):
    """Rank the same persisted chunks using one read-only repeatable-read snapshot."""
    semantic.validate_request(external_id, sha, query, ranking.top_k, path)
    if seed_path is not None:
        content_bytes(git_path(seed_path))
        if not ranking.dependency:
            raise KnowledgeError("Seed context requires the dependency branch.")
    if config is None:
        raise DatabaseUnavailable("PostgreSQL is not configured.")
    identity = provider.identity
    strategy = budget.strategy(identity.tokenizer)
    start = perf_counter()
    vector = semantic.query_vector(provider, query, identity.dimensions) if ranking.semantic else None
    encoded = perf_counter()
    rankings = {}
    with transaction(config, read_only=True) as kb:
        revision_id, scope = semantic.resolve_scope(kb, external_id, sha, identity, strategy)
        selection = (revision_id, strategy, scope["model"]["id"])
        if vector is not None:
            rows = kb.cosine_matches(*selection, vector, ranking.depth, path)
            rankings["semantic"] = [dict(chunk_id=row["chunk_id"], score=semantic.similarity(row["distance"]))
                                    for row in rows]
        else:
            kb.require_searchable(*selection)
        chunks = kb.search_corpus(*selection)
    fetched = perf_counter()
    if seed_path is not None and not any(c["path"] == seed_path for c in chunks):
        raise KnowledgeError("Seed path has no embedded chunks in this revision.")
    eligible = [c for c in chunks if path is None or c["path"] == path]
    corpus = {c["chunk_id"]: c for c in eligible}
    if ranking.lexical:
        rankings["lexical"] = lexical_candidates(eligible, query)
    if ranking.dependency:
        candidates = dependency_candidates(chunks, query, seed_path)
        rankings["dependency"] = [c for c in candidates if c["chunk_id"] in corpus]
    for name in ("lexical", "dependency"):
        if name in rankings:
            rankings[name].sort(key=lambda c: (-c["score"], _location(corpus[c["chunk_id"]])))
    branches, results = fuse(corpus, rankings, ranking)
    return dict(**scope, path=path, seed_path=seed_path, parameters=asdict(ranking),
                candidates=len(corpus), rankings=branches, results=results,
                encode_seconds=encoded - start, database_seconds=fetched - encoded,
                ranking_seconds=perf_counter() - fetched)


def main(argv=None):
    parser = semantic.search_parser(__doc__)
    parser.add_argument("--depth", type=int, default=20, help="Candidates per branch (1 to 200)")
    parser.add_argument("--rrf-constant", type=int, default=60, help="RRF constant (1 to 1000)")
    parser.add_argument("--seed-path", help="Exact Git path supplying dependency context")
    for name in Ranking().weights:
        parser.add_argument(f"--{name}-weight", type=float, default=1.0, help="Default 1, zero disables")

    def retrieve(config, provider, args, budget):
        ranking = Ranking(args.top_k, args.depth, args.rrf_constant, args.lexical_weight,
                          args.semantic_weight, args.dependency_weight)
        return search(config, provider, args.repo_id, args.sha, args.query, budget=budget,
                      ranking=ranking, path=args.path, seed_path=args.seed_path)

    return semantic.run_cli(parser, retrieve, argv)


if __name__ == "__main__":
    raise SystemExit(main())
