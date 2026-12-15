# Faultline

**Paste a bug report. Get the file to open, the lines to read, and the path through the code that put it there, as of any commit.**

Faultline turns a repository's history into one versioned code graph in [HydraDB](https://github.com/hydra-db/hydradb), built with [SelfGraph](https://github.com/hydra-db/selfgraph)'s code indexer. A bug report comes in; Faultline reads the names in it, finds the functions, classes and files they point at, walks the calls, constructors, base classes and imports around them, joins that with what an embedding search finds, and ranks the files. Every answer shows why: the declarations it matched with their line numbers, the edges it followed and the similar passages, each linking to the exact lines at the exact commit.

Built for the HydraDB "Prove It" hackathon. Industry: software engineering (bug triage and coding agents).

<!-- RESULTS:START -->
## Results

SWE-bench Lite, official test split. The question is the issue text; the answer is right when the file the real fix changed is ranked first (or in the top k). Full tables, intervals and per-project numbers: [RESULTS.md](RESULTS.md).

**Retrieval, no LLM call (300 of 300 questions)**

| System | Right file first | In top 3 | In top 5 | In top 10 | Seconds per question |
|---|---|---|---|---|---|
| **Faultline** (code graph in HydraDB + semantic seeds) | 52.3% | 71.7% | 80.0% | 88.7% | 1.71 |
| Vector RAG baseline (all-MiniLM-L6-v2) | 39.3% | 66.0% | 75.7% | 81.7% | 0.16 |
| Ablation: graph only, no semantic seeds | 47.3% | 68.3% | 75.7% | 82.3% | 1.51 |
| Ablation: graph only, name matches without the one-hop walk | 47.7% | 66.3% | 72.3% | 82.0% | 1.51 |
| Ablation: graph only, read at the newest commit, not the issue's | 42.7% | 63.7% | 70.3% | 77.0% | 8.31 |

Faultline puts the right file first +13.0 points more often than vector RAG (95% bootstrap interval +8.0 to +18.0, paired over 300 questions).

**With the same LLM reading each system's context (54 of 300 questions; see the notes for why not all)**

| System | Right file named first | In top 3 | Same, counting only files the context showed | LLM cost per question | LLM seconds per question | Retrieval seconds per question |
|---|---|---|---|---|---|---|
| **Faultline** (code graph in HydraDB + semantic seeds) | 81.5% | 87.0% | 81.5% first, 87.0% top 3 | $0.0022 | 1.41 | 1.67 |
| Vector RAG baseline (all-MiniLM-L6-v2) | 70.4% | 74.1% | 63.0% first, 66.7% top 3 | $0.0020 | 1.52 | 0.22 |

Right file named first, Faultline minus vector RAG: +11.1 points as run (95% interval +1.9 to +22.2); +18.5 points counting only files the context showed (+9.3 to +29.6). The vector baseline's first pick was a file its context never showed on 7.4% of questions (Faultline: 0.0%): these projects are public and the models can name files from memory.

**For scale.** [LocAgent](https://arxiv.org/abs/2503.09089) (Table 4) reports file-level accuracy on 274 of these 300 questions: retrieval without an LLM puts the right file first 38.7% of the time with BM25 and 43.4% to 52.6% with code embedding models (E5, Jina-Code, CodeSage, CodeRankEmbed); LLM agents reach 57.3% to 77.7% at tens of cents per question. Those numbers are on a slightly different subset, so they are context and not a head-to-head.
<!-- RESULTS:END -->

## Who needs this, and would they pay

**The job.** Before anyone fixes a bug, someone has to find where it lives. On a large codebase that is the slow part of triage: the on-call engineer reads the report, greps, opens ten files, asks in chat who owns the module. Coding agents do the same thing with tokens: they list directories, grep and read files until they find the place, and every step is a model call.

**Three buyers, in the order we would sell to them.**

1. **Teams running coding agents on their own repositories.** Finding the file is the first step of every agent run, and the agent pays for it in model calls. Faultline answers it with graph reads and one small embedding, no LLM call (the retrieval-only table above), and hands the agent a short list with line ranges instead of a directory to explore. It ships as an HTTP endpoint (`POST /api/locate`) and as an MCP server (`python -m faultline.mcp_server`, tool `locate_bug`), so it drops into an agent as one tool. The buyer is the platform or developer-productivity lead who already has a monthly model bill to point at.
2. **Support and triage teams for software with many deployed versions.** A customer on release 4.2 reports a bug; the code on the main branch has moved since. Faultline reads the graph as of the commit the customer runs, so the file and line numbers it returns are the ones in the customer's version. The ablation above measures what goes wrong without this.
3. **Maintainers of large open-source projects**, who triage far more issues than they can read closely. A bot that comments "probably `requests/sessions.py`, `resolve_redirects`, lines 89 to 195, and here is why" on a new issue saves the first reply.

**Why they would trust it.** The answer is not a guess from a model. Each ranked file comes with the declarations that matched the report and the edges that reached it, and each of those is a link to the lines at that commit. A wrong answer is visibly wrong in ten seconds, which is what makes a triage tool usable.

**Pricing we would test.** Per repository per month for the hosted index (a repository's whole history is one graph, so storage grows with the code that changes, not with the number of commits), plus a per-call price for the endpoint that undercuts what an agent spends finding the file itself. The self-hosted path is this repository plus the HydraDB container.

**What it is not.** It does not write the fix, and it only reads Python today (SelfGraph's indexer covers more languages; the term index and ranking here are language-neutral).

## How it works

```
git history ──SelfGraph parser + resolver──▶ facts per commit ──merge──▶ one versioned graph in HydraDB
                                                                            │
bug report ──terms──▶ seek Term nodes ──▶ declarations ──walk CALLS / CONSTRUCTS / EXTENDS / IMPORTS──▶ graph ranking ─┐
bug report ──embedding──▶ similar code chunks (the baseline's own index) ──▶ semantic seeds ──────────────────────────┴─▶ fused files + evidence
```

**The graph.** For each commit, SelfGraph's tree-sitter parser and resolver produce `File`, `Class`, `Function` and `Method` entities and `CONTAINS`, `IMPORTS`, `CALLS`, `CONSTRUCTS` and `EXTENDS` relations. Faultline folds all the commits of a repository into one graph: every node and edge carries the snapshot ranges in which it exists (`spans`, for example `0-12|20-40`), and a node's spans also carry its line numbers in each range, because code moves. A repository with 114 indexed commits is stored once, not 114 times.

**The term index is graph too.** Each declaration's name is split into terms (`resolve_redirects` gives `resolve_redirects`, `resolve`, `redirects`; a file gives its path, its path suffixes and its stem), and each term is a `Term` node with a `NAMES` edge to the declaration. The first words of a docstring become `DESCRIBES` edges. So "find what this report talks about" is a seek on `Term` ids followed by one hop, and it is filtered to the snapshot being asked about.

**Retrieval.** `faultline/issue.py` reads the report: file paths and traceback frames weigh most, then identifiers, then plain words. `faultline/retrieve.py` seeks those terms, scores the declarations they name (rarer terms count more), then walks one hop out and one hop in along `CALLS`, `CONSTRUCTS`, `EXTENDS` and `IMPORTS` from the best ones. A file's score is what its own declarations matched plus what reached it over edges. All of it is a handful of HydraDB queries, as of one snapshot.

**Semantic seeds.** Bug reports written as prose ("the admin shows the wrong total when...") often name no identifier at all. For those, Faultline takes the files an embedding search finds, from the very same index the baseline uses, and joins the two rankings with reciprocal rank fusion: a file scores `1 / (60 + rank)` in each list and the scores add (`faultline/fuse.py`). The constant is the standard one and there are no weights, so nothing here was fitted. Because the embeddings are the baseline's, the difference between Faultline and the baseline is exactly the graph. The graph-only row in the results shows it alone.

**The answer step.** For the benchmark's LLM column, the model gets the report, the first 30 ranked files with one line of evidence each, and code for the first ten (the matched declarations by their exact line ranges, and the similar passages), and names the files. The baseline gets the same prompt, the same model and the same context budget, with its top chunks instead.

### What the graph does that a vector index could not

- **It answers as of a commit from one store.** A bug is reported against a version. The same query with a different snapshot number returns that version's files and line numbers. The "newest commit" row in the results is the same graph read at the newest snapshot instead of the issue's commit: 42.7% right file first instead of 47.3%, and 77.0% in the top 10 instead of 82.3%, on all 300 questions.
- **It reaches files that share no words with the report.** A report names a symptom in one function; the fix is often in the class it constructs or the function it calls. Those files are one edge away in the graph and nowhere near in embedding space. On the tuning split, switching the walk off drops the graph's top-10 accuracy from 68.9% to 61.8% (`results/tune/graph_tuning.txt`). On the test split the effect is smaller and sits in the middle of the list: the walk lifts graph-only top-3 from 66.3% to 68.3% and top-5 from 72.3% to 75.7%, and changes top-1 and top-10 by less than half a point (the no-walk row in the results).
- **It matches names exactly.** `resolve_redirects` in a report is a seek on one `Term` node and one hop to the method, at the right commit. An embedding of a 25-line window around it is a blur of everything else in the window, which is why the baseline finds the right neighbourhood (top 10) far more often than the right file (top 1).
- **It shows its path.** Every ranked file lists the matched declarations and the edges that reached it, each with a link to the lines at that commit. A similarity score cannot be checked; an edge can.

## The benchmark and the baseline

**Benchmark.** [SWE-bench Lite](https://www.swebench.com/), official test split: 300 real GitHub issues from 12 Python projects, each with the commit it was filed against and the patch that fixed it. The gold answer for a question is the set of files that patch changes (one file for every question in this split). The question is the issue text; no hints. This is the "which file" task that SWE-bench papers report as file-level localization.

**Baseline.** Vector RAG over the same files at the same commit: each file is cut at function and class boundaries into chunks of at most 25 lines with a path header, embedded with `sentence-transformers/all-MiniLM-L6-v2`, and ranked by cosine similarity to the issue (the issue is embedded in up to four 1,000-character windows and a chunk takes its best window). A file's rank is its best chunk's rank.

**What is held equal.**

- The corpus: `.py` files, test files left out (`faultline/paths.py`), for both systems. No gold file in the dev or test split is excluded by that rule.
- The commit: both systems see the repository exactly as of the issue's base commit.
- The answer step: same model, same prompt, same context budget (14,000 characters of context and 6,000 of issue), temperature 0.
- The scoring: a question is right at k when the gold file is in the top k.

**What was tuned, and on what.** The graph retriever's weights (`config.json`) were chosen on the full SWE-bench dev split (225 issues from six projects that do not appear in the test split) by `tune.py`. The fusion has no settings. The baseline has no free settings beyond the chunking above. See "Honest notes" for the two design decisions that were made after early test-split numbers were seen.

## Run it

Needs Python 3.11, Docker and git.

```
make setup hydradb-up data     # venv, HydraDB 0.5.0 in Docker, SWE-bench Lite, clones of the 18 projects
make eval                      # facts -> graph -> vectors -> retrieval -> answers -> scores
make score                     # recompute every table from the committed per-question results
make demo                      # the app on http://localhost:8000
make test                      # unit tests
```

`make eval` rebuilds everything from the git histories. On a six-core laptop the slow steps are SelfGraph's resolver on the largest projects and the baseline's embeddings (hours). `make score` needs none of that: the per-question rankings and every model reply are committed under `results/`, so the tables can be checked in seconds. Without an LLM key, the answer step replays the cached replies.

**For an agent.** `python -m faultline.mcp_server` is a Model Context Protocol server over stdio with two tools, `list_repositories` and `locate_bug` (repository, report text, optional commit). A reply looks like this (a real benchmark issue, `psf__requests-1963`; the fix was in `requests/sessions.py`):

```
psf/requests as of 110048f983 (snapshot 2 of 6)
1. requests/sessions.py  (graph rank 1, semantic rank 1)
   declares class SessionRedirectMixin at lines 83-184
   declares method SessionRedirectMixin.resolve_redirects at lines 84-184
   Session -EXTENDS-> SessionRedirectMixin
   Session.send -CALLS-> SessionRedirectMixin.resolve_redirects
   similar code at lines 84-108
   https://github.com/psf/requests/blob/110048f9837f8441ea536804115e80b69f400277/requests/sessions.py
2. requests/api.py  (graph rank 2, semantic rank 4)
   ...
```

**The app.** `make demo` serves the page in `web/`. The first tab is the benchmark explorer: every test question with both systems' answers side by side, filterable to "graph right, vector wrong" and the reverse. The second tab is live: pick a repository and a commit, paste a report, and the answer comes from HydraDB with links to GitHub at that commit.

## Layout

| Path | What it does |
|---|---|
| `faultline/build_facts.py` | SelfGraph parser and resolver over every benchmark commit, read straight from git objects |
| `faultline/load_graph.py` | folds a repository's commits into one versioned graph and writes it to HydraDB |
| `faultline/graphdb.py` | the HydraDB reads: terms, walks, contents, all as of a snapshot |
| `faultline/issue.py`, `faultline/retrieve.py` | report to terms, terms to ranked files with evidence |
| `faultline/fuse.py` | joins the graph's ranking with the semantic seeds |
| `faultline/vector.py` | the vector RAG baseline |
| `faultline/answer.py`, `faultline/answers_run.py`, `faultline/llm.py` | the answer step, paired and cached |
| `faultline/evaluate.py`, `faultline/report.py` | scoring and the generated `RESULTS.md` |
| `faultline/app.py`, `faultline/locate.py`, `web/` | the app |
| `faultline/mcp_server.py` | the same call as a tool for coding agents (MCP over stdio) |
| `tune.py`, `config.json` | settings chosen on the tuning split |

## Honest notes

- **How SelfGraph and HydraDB are used.** SelfGraph's code parser and resolver (`selfgraph.code`) produce every entity and relation in the graph; HydraDB stores the graph and answers every graph read. The write path is ours: SelfGraph's `graph.code.index` writes one file per transaction and was far too slow for more than 500 commits, so Faultline runs the parser and resolver in memory and writes the facts to HydraDB over Bolt in batches, in its own versioned layout (`spans` on every node and edge). Details and timings are in [docs/SELFGRAPH_FINDINGS.md](docs/SELFGRAPH_FINDINGS.md).
- **Two resolver workarounds, needed only on the 0.3.0 release.** SelfGraph 0.3.0's resolver recurses without end on django. `faultline/sg_patch.py` adds two re-entrancy guards; on projects that resolve without them the facts are identical with and without (checked on requests and flask). SelfGraph's main branch has since fixed both (its issue #1408) and added `code.commits` and `at_commit`; this build uses the 0.3.0 release from PyPI, where neither existed.
- **The semantic seeds are not in HydraDB.** They are the baseline's own in-memory index. The graph, the term index and every evidence path are in HydraDB.
- **Two decisions were made after early test-split numbers were seen**, and nothing else was. (1) The first version was graph only. On the first 153 test questions it beat vector RAG at rank 1 (47.7% to 35.9%) and lost at top 5 (72.5% to 77.8%), because prose reports name no identifiers. We added the semantic seeds with the standard fusion, computed once, with nothing to fit. The graph-only row stays in the results. (2) The first answer-step context for the graph listed names with little code, and 15 of the first 44 model replies came back empty because the reasoning models ran out of their 700-token reply budget (both systems). We raised the budget, set reasoning effort to low, and changed the context to show code for the first ten files, checked on 15 tuning-split questions; every earlier test answer was discarded and regenerated.
- **The answer step does not cover all 300 questions.** The only LLM key available was a free tier with 200,000 tokens per day per model, so the answer step ran on three models (each question answered by one model for both systems) for as many questions as the allowance covered, in a seeded shuffled order. The first 28 were answered while only django, pytest and sphinx had rankings, so those projects are over-represented; `RESULTS.md` lists the answered questions by project. The retrieval-only table covers all 300. With any OpenAI-compatible key, `make answers` finishes the rest.
- **These models know these repositories.** SWE-bench projects are very likely in these models' training data, and the model sometimes names a file it was never shown. The "grounded" row reads the same replies strictly: a named file counts only if the context showed it. On a private codebase only the grounded reading applies.
- **Latency was measured on a six-core laptop** with HydraDB in Docker on the same machine, nothing cached between questions. Faultline's time is its HydraDB reads (about 11 per question, sent together where they are independent; mean 1.5 s, median 1.2 s) plus the baseline's own search and the fusion. The baseline's time is one query embedding and an in-memory search, with that commit's index already assembled in memory.
- **The baseline's embedding model is small** (all-MiniLM-L6-v2, chosen so the whole corpus could be embedded on a laptop in the time available). A stronger model would lift the baseline and Faultline's semantic seeds alike.
- **Timing of this write-up.** The graph numbers for all 300 questions were complete before the hackathon deadline (03:30 UTC, 15 December 2026); the baseline's embeddings for the largest project finished on a laptop hours later than planned, so the 300-question comparison and this README were finalized after it.
- **Test files are left out of the corpus** for both systems; no gold file is a test file.
- **Python only**, and one hop of walking. Both are choices of this build, not limits of the graph.

