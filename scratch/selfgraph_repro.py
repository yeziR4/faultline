"""Two unbounded recursions in SelfGraph 0.3.0's code resolver, each from a few lines of Python.

Uses only SelfGraph's own parser and resolver (no Faultline code, no database):

    pip install selfgraph==0.3.0
    python scratch/selfgraph_repro.py
"""
import sys
import threading

from selfgraph.code._facts import assign_ids
from selfgraph.code._model import ProjectModel, SourceFile
from selfgraph.code._parse import parse_file
from selfgraph.code._resolve import resolve

CASES = {
    # A package star-imports one of its own modules; anything then asks the package for a name it does not
    # define itself. _top -> _member -> _top on the same (file, name) without end.
    # Real code: django/db/migrations/__init__.py ("from .operations import *").
    "star import inside a package": {
        "pkg/__init__.py": "from .sub import *\n",
        "pkg/sub.py": "A = 1\n",
        "app.py": "from pkg import Missing\n",
    },
    # A field assigned from a call to itself. _method -> _eval -> _resolve -> _final -> _method without end.
    # Real code: django/contrib/postgres/fields/ranges.py ("self.base_field = self.base_field()").
    "field assigned from a call to itself": {
        "m.py": "class F:\n    def __init__(self):\n        self.base = self.base()\n",
    },
    "control: an ordinary package": {
        "pkg/__init__.py": "from .sub import A\n",
        "pkg/sub.py": "A = 1\n",
        "app.py": "from pkg import A\n",
    },
}


def run(label: str, files: dict[str, str]) -> None:
    models = [parse_file(SourceFile(0, path, path, "python", text)) for path, text in files.items()]
    project = ProjectModel(roots=["/repro"], names=[""], files=models, configs=[])
    assign_ids(project)
    try:
        print(f"{label}: resolved, {len(list(resolve(project)))} edges")
    except RecursionError:
        print(f"{label}: RecursionError")


def main() -> None:
    for label, files in CASES.items():
        run(label, files)


if __name__ == "__main__":
    sys.setrecursionlimit(3000)
    threading.stack_size(64 * 1024 * 1024)
    t = threading.Thread(target=main)
    t.start()
    t.join()
