"""Fast checks of the pieces every reported number depends on. No services needed: python -m pytest -q tests"""
from faultline.evaluate import hit
from faultline.graphdb import covers, doc_words, key, name_terms, split_words
from faultline.issue import issue_terms
from faultline.paths import in_corpus, is_test_path
from faultline.vector import chunks


def test_corpus_rule_is_shared_and_drops_tests_only():
    assert in_corpus("django/db/models/query.py")
    assert not in_corpus("tests/queries/test_q.py")
    assert not in_corpus("lib/matplotlib/tests/test_axes.py")
    assert not in_corpus("conftest.py")
    assert not in_corpus("README.rst")
    assert in_corpus("sympy/testing/runtests.py")  # a library module that the benchmark's fixes do change
    assert is_test_path("pkg/foo_test.py")


def test_spans_answer_as_of_a_snapshot():
    for k in (0, 12, 33):
        assert covers("0-12|20-40", k) == (0, 0)
    assert covers("0-12|20-40", 13) is None and covers("0-12|20-40", 41) is None
    assert covers("0-2:10:20|3-5:14:26", 4) == (14, 26)  # the declaration moved between snapshots 2 and 3


def test_ids_are_stable_non_negative_integers():
    a = key("psf/requests", "x")
    assert a == key("psf/requests", "x") and a != key("psf/requests", "y") and a != key("pallets/flask", "x")
    assert 0 <= a < 2 ** 63


def test_names_split_into_terms():
    assert split_words("resolve_redirects") == ["resolve", "redirects"]
    assert "session" in split_words("HTTPSessionAdapter")
    terms = name_terms("Method", "Session.resolve_redirects", "requests/sessions.py")
    assert {"resolve_redirects", "resolve", "redirects"} <= terms  # the class has its own node and terms
    file_terms = name_terms("File", "src/pkg/core/linter.py", "src/pkg/core/linter.py")
    assert {"src/pkg/core/linter.py", "pkg/core/linter.py", "core/linter.py", "linter"} <= file_terms


def test_docstring_words():
    text = 'def separable(model):\n    """Compute the separability matrix of a compound model."""\n    return 1\n'
    assert doc_words(text, 1) == ["compute", "separability", "matrix", "compound", "model"]
    assert doc_words("x = 1\n", 1) == []


def test_issue_terms_prefer_paths_and_identifiers():
    w = issue_terms('Traceback:\n  File "/usr/lib/site-packages/requests/sessions.py", line 12, in resolve_redirects\n'
                    "`Session.resolve_redirects` copies the request. See https://github.com/psf/requests/issues/1")
    assert w["requests/sessions.py"] >= 3.0
    assert w["resolve_redirects"] > w.get("copies", 0)
    assert not any("github" in t for t in w)


def test_chunks_cover_the_file_and_respect_boundaries():
    text = "import os\n\n\ndef a():\n    return 1\n\n\nclass B:\n    def c(self):\n        return 2\n" + "x = 1\n" * 60
    cs = chunks(text)
    assert cs[0][0] == 1 and cs[-1][1] >= 60
    assert all(b - a < 25 for a, b, _ in cs)
    assert all(nxt[0] == cur[1] + 1 for cur, nxt in zip(cs, cs[1:]))


def test_hit_needs_every_gold_file():
    assert hit(["a.py", "b.py"], ["a.py"], 1)
    assert not hit(["b.py", "a.py"], ["a.py"], 1)
    assert hit(["b.py", "a.py"], ["a.py", "b.py"], 2) and not hit(["b.py", "c.py", "a.py"], ["a.py", "b.py"], 2)


def test_fusion_is_reciprocal_rank_with_no_weights():
    from faultline.fuse import K, fuse

    graph = [{"path": "a.py", "matched": [{"name": "A"}], "reached": []}, {"path": "b.py", "matched": [], "reached": []}]
    fused = fuse(graph, ["b.py", "c.py"], [(0.9, "b.py", 1, 25), (0.8, "c.py", 1, 25)])
    assert [f["path"] for f in fused] == ["b.py", "a.py", "c.py"]  # in both lists beats first in one
    assert abs(fused[0]["score"] - (1 / (K + 2) + 1 / (K + 1))) < 1e-12
    assert fused[1]["matched"] == [{"name": "A"}] and fused[1]["vector_rank"] is None
    assert fused[2]["graph_rank"] is None and fused[2]["chunks"] == [(0.8, 1, 25)]
    assert [f["path"] for f in fuse(graph, [], [])] == ["a.py", "b.py"]  # no seeds: the graph's own order
