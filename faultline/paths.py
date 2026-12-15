"""One rule, used by every system: which files are part of the searchable corpus."""
from __future__ import annotations

import fnmatch

_TEST_DIRS = {"tests", "test", "testing"}
_TEST_FILES = ("test_*.py", "*_test.py", "*_tests.py", "tests.py", "conftest.py")


def is_test_path(path: str) -> bool:
    """A test file: under a tests/ folder or named like one. SWE-bench gold patches never touch these
    (test changes are a separate field), so no system searches them."""
    parts = path.split("/")
    if any(p in _TEST_DIRS for p in parts[:-1]) and not path.startswith("sympy/testing/"):
        return True
    return any(fnmatch.fnmatch(parts[-1], pat) for pat in _TEST_FILES)


def in_corpus(path: str) -> bool:
    return path.endswith(".py") and not is_test_path(path)
