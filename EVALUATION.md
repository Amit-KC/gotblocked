# Evaluation

The test corpus in `tests/corpus/` is a regression suite: every page is a hand-picked
case a rule must get right. It can't tell you how gotblocked does on the open web.
This file can.

## How it was measured

1. **Data.** One WARC file from Common Crawl's November 2026 crawl
   (`CC-MAIN-2026-47`), picked at random with a fixed seed:
   `crawl-data/CC-MAIN-2026-47/segments/1793958567133.5/warc/CC-MAIN-20261107185620-20261107215620-00900.warc.gz`.
   It holds 22,058 responses, of which 21,733 are HTML. Common Crawl is close to a
   random sample of the ordinary web, so it measures how often gotblocked flags pages
   in the wild and how often those flags are right.
2. **Run.** `benchmarks/eval_commoncrawl.py` gives every HTML page a verdict and
   saves every flagged page plus a random sample of 300 `ok` pages.
3. **Label.** Each of those 500 pages was labelled with what it really is (`ok`,
   `challenge`, `js_required`...), from its readable text, title and URL. Labels
   record the true kind, not "right or wrong", so the same labels score any version.
4. **Score.** `benchmarks/label.py --report`. Intervals are 95% Wilson intervals.

**Who labelled:** Claude, an AI assistant, working through each page's text. The
labels haven't been reviewed by a person yet. They're published in
[`benchmarks/labels/`](benchmarks/labels/), with a note on every borderline call, so
anyone can check or redo them. 7 pages were too unclear to call and are left out.

## Results

| | 0.1.1 | Unreleased |
|---|---|---|
| Pages flagged | 200 (0.92%) | 169 (0.78%) |
| Flags with the right kind | 83.3% (77.5–87.9%) | **94.6%** (90.1–97.2%) |
| Flags that really weren't the page | 85.9% (80.3–90.0%) | **97.6%** (94.0–99.1%) |
| `ok` pages that weren't the page (miss rate) | 5.1% (3.1–8.2%) | 5.1% (3.1–8.2%) |

The unreleased version fixes two heuristics this evaluation caught (see the
changelog). That removed 30 flags: 24 false alarms, and 6 real login walls that
encode their return address in a way the new check doesn't recognise.

**By check (unreleased):**

| Evidence | Right |
|---|---|
| `heuristic:empty-body` | 68/68 |
| `heuristic:not-found-title` | 12/12 |
| `heuristic:login-url` | 34/34 |
| `heuristic:javascript-shell` | 42/51 (5 of the 9 are challenges, flagged as the wrong kind) |
| `rule:perimeterx-captcha` | 2/2 |
| `rule:alibaba-punish` | 1/1 |

Every vendor-rule hit was a real challenge: Common Crawl's own crawler was served
Walmart's "Robot or human?" page and an Alibaba punish page, and stored them as
ordinary pages.

## What it misses

15 of the 295 sampled `ok` pages weren't the real page:

- **7 challenge pages** reading "One moment, please... Please wait while your
  request is being verified". It's one hosting-level bot check, used by many small
  sites. **A rule for it is the most valuable next step.**
- **6 JavaScript shells.** Some ask for JavaScript in other languages; others are app
  shells with no notice at all, which one response can't reveal.
- **1 F5 BIG-IP "Request Rejected"** page served with a 200.
- **1 "Site is undergoing maintenance"** page served with a 200.

## Limits

- **One WARC file and one labeller.** Treat the numbers as a first measurement, not a
  final one.
- **Common Crawl is rarely blocked.** Its crawler is polite and widely allowed, so
  vendor challenges are rare here. Recall on Cloudflare, Akamai, DataDome and the
  rest is not measured by this file. A sweep of popular sites with a plain client
  is planned for that.
- **Pages are judged from their text.** Pages that only make sense rendered (images,
  apps) were the hardest calls, and most of the 7 "unsure" pages are of that kind.

## Reproduce it

```
curl -O https://data.commoncrawl.org/crawl-data/CC-MAIN-2026-47/segments/1793958567133.5/warc/CC-MAIN-20261107185620-20261107215620-00900.warc.gz
uv run python benchmarks/eval_commoncrawl.py CC-MAIN-20261107185620-20261107215620-00900.warc.gz --out .eval/run
uv run python benchmarks/label.py .eval/run --report --labels benchmarks/labels/CC-MAIN-2026-47-00900.jsonl
```
