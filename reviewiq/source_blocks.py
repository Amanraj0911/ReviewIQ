"""Bounded structural hints for optional evidence. Never execute repository text."""
import ast
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
import re


@dataclass(frozen=True, order=True)
class Span:
    start: int
    end: int
    kind: str
    # Private matching hints. Coordinates still identify a proposal within one snapshot.
    symbol: str = field(default="", compare=False, repr=False)
    declaration: int = field(default=0, compare=False)
    body_start: int = field(default=0, compare=False)


def _python(text):
    branches = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.With,
                ast.AsyncWith, ast.Match, ast.ExceptHandler)
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            yield Span(start, node.end_lineno, "function", node.name, node.lineno, node.body[0].lineno)
        elif isinstance(node, branches):
            yield Span(node.lineno, node.end_lineno, "branch")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            yield Span(node.lineno, node.end_lineno, "import")


# Recognize a conservative subset. Treat strings and comments as opaque tokens.
# Interpolation, raw literals, directives and unmatched delimiters disable these hints.
_TOKEN = re.compile(
    r'//[^\n]*|/\*.*?\*/|@"(?:""|[^"])*"|"(?:\\[^\n]|[^"\\\n])*"'
    r"|\'(?:\\[^\n]|[^'\\\n])*\'|\s+|\w+|.", re.S)
_BRANCH = {"if", "else", "switch", "try", "catch", "finally", "while", "for", "foreach",
           "using", "lock", "do"}


def _tokens(text):
    line = 1
    for match in _TOKEN.finditer(text):
        token = match.group()
        unterminated = token == "/" and text.startswith("/*", match.start())
        if token in ('"', "'", "$", "#") or unterminated or text.startswith('"""', match.start()):
            raise ValueError("Unsupported C# syntax.")
        if not token.isspace() and not token.startswith(("//", "/*")):
            yield token, line
        line += token.count("\n")


def _header(tokens):
    """Recognize braced statement headers or simple method signatures only."""
    if not tokens:
        return None
    if tokens[0] in _BRANCH:
        return "branch"
    if "(" in tokens and tokens[-1] == ")":
        prefix = tokens[:tokens.index("(")]
        if (len(prefix) >= 2 and prefix[-1].isidentifier()
                and not {"=", "new", "return", "class", "record", "delegate"} & set(prefix)):
            return "method"
    return None


def _csharp(text):
    stack, header, closed = [], [], []
    previous = None
    for token, line in _tokens(text):
        if token in ("(", "["):
            stack.append((token, None))
        elif token in (")", "]"):
            if not stack or stack.pop()[0] != {")": "(", "]": "["}[token]:
                raise ValueError("Unbalanced delimiters.")
        if token == "{":
            kind = _header(header)
            first = start if header else line
            if header and header[0] in ("else", "catch", "finally"):
                if previous is None or previous.kind != "branch":
                    raise ValueError("Uncertain branch chain.")
                # Replace the earlier prefix with its entire if/else or try/catch/finally chain.
                first = closed.pop().start
            symbol = header[header.index("(")-1] if kind == "method" else ""
            stack.append(("{", (first, kind, symbol, line+1)))
            header, previous = [], None
        elif token == "}":
            if not stack or stack[-1][0] != "{":
                raise ValueError("Unbalanced block.")
            _, (first, kind, symbol, body_start) = stack.pop()
            header, previous = [], None
            if kind:
                previous = Span(first, line, kind, symbol, first, body_start) if symbol else Span(first, line, kind)
                closed.append(previous)
        elif token == ";" and (not stack or stack[-1][0] == "{"):
            header, previous = [], None
        else:
            if not header:
                start = line
            header.append(token)
    if stack:
        raise ValueError("Incomplete C# block.")
    return closed


class Boundaries:
    """Only inspect touched files, once per revision. Bound total parsing per review."""
    def __init__(self, lines):
        self.lines = lines
        self.cache = {}
        self.remaining = 512 * 1024
        self.reasons = Counter()

    def spans(self, side, path):
        key = side, path
        if key not in self.cache:
            self.cache[key] = self._inspect(side, path)
        return self.cache[key]

    def _inspect(self, side, path):
        parse = {".py": _python, ".cs": _csharp}.get(PurePosixPath(path).suffix.lower())
        lines = self.lines[side][path]
        if parse is None:
            self.reasons["unsupported_language"] += 1
        elif len(lines) > 1500 or sum(map(len, lines)) + len(lines) > min(65536, self.remaining):
            self.reasons["parse_limit"] += 1
        else:
            text = "\n".join(lines)
            self.remaining -= len(text) + 1
            try:
                if "\r" in text:
                    raise ValueError("Ambiguous newline.")
                parsed = list(parse(text))
                bodies = [s for s in parsed if s.symbol]
                if len(bodies) != len(set(bodies)):
                    raise ValueError("Ambiguous callable coordinates.")
                spans = tuple(sorted(set(parsed)))
                if spans:
                    return spans
                self.reasons["no_recognized_body"] += 1
            except (ValueError, SyntaxError, RecursionError):
                self.reasons["uncertain_syntax"] += 1
        return ()
