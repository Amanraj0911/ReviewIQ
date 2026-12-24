"""Deterministic whole-line chunks. The caller supplies the actual tokenizer."""
from dataclasses import dataclass
import json
import os
from pathlib import PurePosixPath
import re

from .index import source_lines
from .knowledge import validate_chunk


@dataclass(frozen=True)
class Budget:
    target: int = 384
    maximum: int = 512
    overlap: int = 64

    def __post_init__(self):
        if (any(type(x) is not int for x in (self.target, self.maximum, self.overlap))
                or not 0 <= self.overlap < self.target <= self.maximum <= 512):
            raise ValueError("Invalid chunk token limits.")

    @classmethod
    def from_env(cls):
        return cls(target=int(os.getenv("REVIEWIQ_CHUNK_TARGET", "384")),
                   maximum=int(os.getenv("REVIEWIQ_CHUNK_MAX", "512")),
                   overlap=int(os.getenv("REVIEWIQ_CHUNK_OVERLAP", "64")))

    def strategy(self, tokenizer):
        settings = [self.target, self.maximum, self.overlap, tokenizer]
        return "lines-v1/" + json.dumps(settings, separators=(",", ":"))


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    start: int
    end: int
    text: str


BOUNDARIES = {
    ".py": re.compile(r"(?:async\s+)?(?:def|class)\s+|@"),
    ".cs": re.compile(r"(?:public|private|protected|internal|class|interface|record|struct|namespace)\s+"),
    ".js": re.compile(r"(?:export|async|class|function|const)\s+"),
    ".ts": re.compile(r"(?:export|async|class|function|const|interface|type|enum)\s+"),
}
BOUNDARIES[".tsx"] = BOUNDARIES[".ts"]
BOUNDARIES[".jsx"] = BOUNDARIES[".js"]


def plan(path, source, count_tokens, budget):
    """Return chunks and individually excluded over-limit lines. Empty files have no chunks."""
    if not source.strip():
        return [], []
    lines = source_lines(source)
    boundary = BOUNDARIES.get(PurePosixPath(path).suffix.lower())
    chunks, excluded = [], []
    start = frontier = 0
    while start < len(lines):
        end = start
        preferred = None
        # The line cap bounds tokenizer work on whitespace-heavy inputs.
        while end < min(start + 128, len(lines)):
            count = count_tokens("\n".join(lines[start:end+1]))
            if count > budget.maximum:
                break
            end += 1
            if end > frontier and count >= budget.target // 2 and end < len(lines):
                following = lines[end].lstrip()
                if not following or (boundary and boundary.match(following)):
                    preferred = end
            if end > frontier and count >= budget.target:
                end = preferred or end
                break
        if end <= frontier:
            if start < frontier:
                start = frontier  # Release overlap to make room for the next whole line.
            else:
                excluded.append(start + 1)
                start = frontier = start + 1
            continue
        text = "\n".join(lines[start:end])
        validate_chunk(source, start+1, end, text)
        chunks.append(Chunk(len(chunks), start+1, end, text))
        frontier = end
        next_start = end
        if end < len(lines) and budget.overlap:
            while next_start > start + 1:
                if count_tokens("\n".join(lines[next_start-1:end])) > budget.overlap:
                    break
                next_start -= 1
        start = next_start
    return chunks, excluded
