"""Read a bug report: pull out the names, paths and words worth looking up in the graph."""
from __future__ import annotations

import math
import re

from .graphdb import split_words

_CHAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_PATH = re.compile(r"[A-Za-z0-9_./\\-]*[A-Za-z0-9_]\.py\b")
_FENCE = re.compile(r"```.*?```", re.S)
_INLINE = re.compile(r"`[^`\n]+`")
_URL = re.compile(r"(?:https?://|www\.)\S+")
_NOT_MODULES = {"md", "com", "org", "net", "gov", "edu", "io", "html", "htm", "txt", "json", "yml", "yaml", "toml", "cfg", "ini", "rst",
                "sql", "csv", "png", "jpg", "svg", "pdf", "sh", "js", "css", "xml", "log", "lock", "g", "e", "i", "etc"}
_FRAME = re.compile(r'File "([^"]+)", line (\d+), in (\S+)')
STOP = set("""
the and for that this with from have has not are was but all any can will would should could when then than there here
what which where while into out over under more most some such only also just like been being does did done use used
using get got see say one two new now how why who its it's his her our your their them they you she him had may might
must shall about after before again same other each both few because very too via per etc e.g i.e issue bug error
errors problem expected actual result results output input example code file files line lines version versions python
true false none null self cls def class return import pass raise try except finally else elif lambda yield assert
print str int float bool list dict set tuple len type object args kwargs value values name names data test tests
case cases following instead however currently think seems appears looks need needs want make makes made work works
working fails failed failing fix fixed call calls called run running raised raises behavior behaviour description
steps reproduce traceback most recent last above below http https www com org html
""".split())


def _is_strong(part: str, chain: str, in_code: bool, called: bool) -> bool:
    if in_code or called or "." in chain:
        return True
    if "_" in part.strip("_"):
        return True
    return bool(re.search(r"[a-z][A-Z]", part)) or bool(re.match(r"[A-Z][a-z]+[A-Z]", part))


def issue_terms(text: str) -> dict[str, float]:
    """Lookup terms of an issue with a weight each: exact names and paths weigh most, plain words least."""
    text = _URL.sub(" ", text)
    code_spans: list[tuple[int, int]] = [m.span() for m in _FENCE.finditer(text)] + [m.span() for m in _INLINE.finditer(text)]

    def in_code(pos: int) -> bool:
        return any(a <= pos < b for a, b in code_spans)

    counts: dict[str, float] = {}
    best: dict[str, float] = {}

    def add(term: str, weight: float) -> None:
        term = term.lower()
        if len(term) < 3 or term in STOP or term.isdigit():
            return
        counts[term] = counts.get(term, 0) + 1
        best[term] = max(best.get(term, 0.0), weight)

    for m in _PATH.finditer(text):
        path = m.group(0).replace("\\", "/").lstrip("./")
        segments = [s for s in path.split("/") if s]
        for i in range(len(segments)):
            add("/".join(segments[i:]), 3.0)
        add(segments[-1][:-3], 1.0)
    for m in _FRAME.finditer(text):
        add(m.group(3).split(".")[-1], 1.5)
    for m in _CHAIN.finditer(text):
        chain = m.group(0)
        called = text[m.end():m.end() + 1] == "("
        code = in_code(m.start())
        parts = [p for p in chain.split(".") if p]
        if len(parts) > 1 and not chain.endswith(".py") and parts[-1].lower() not in _NOT_MODULES and parts[0].lower() not in ("e", "i"):
            add("/".join(parts) + ".py", 2.5)  # a dotted module path names a file
            add("/".join(parts) + "/__init__.py", 2.5)
            for i in range(1, len(parts)):
                add("/".join(parts[:i]) + ".py", 2.0)
        for i, part in enumerate(parts):
            strong = _is_strong(part, chain, code, called and i == len(parts) - 1)
            weight = 1.0 if strong else 0.3
            add(part, weight)
            if i:
                add(parts[i - 1] + "." + part, 1.5)
            words = split_words(part)
            if len(words) > 1:
                for w in words:
                    add(w, weight * 0.5)
    return {t: best[t] * (1.0 + math.log(counts[t])) for t in best}
