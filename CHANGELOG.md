# Changelog

## Unreleased

- New rule `one-moment-please`: a hosting-level bot check served with a 200 ("One
  moment, please... Please wait while your request is being verified"). It was the
  largest miss in the Common Crawl evaluation: the rule matches 510 of 21,733 pages
  in one file and 77 of 21,791 in another, every one of them this challenge.

- New optional argument `inspect(..., requested_url=...)`: the URL you asked for, when
  the client followed redirects. `inspect_response()`, the Scrapy middleware and
  `gotblocked check` fill it in from the redirect history.
- Fewer false positives, found by running gotblocked over a Common Crawl sample
  (21,733 pages; flags went from 200 to 169):
  - The JavaScript-shell check measured readable text in the first 64 KB only, so
    real pages with a huge `<head>` looked empty. It now checks the whole body.
  - A login page you requested directly is no longer a login wall. It needs a
    redirect from another URL, or a return-to parameter such as `?next=`.
- `benchmarks/eval_commoncrawl.py` and `benchmarks/label.py`: run gotblocked over a
  Common Crawl WARC file and label a sample by hand to measure precision and misses.
  Method, labels and results are in `EVALUATION.md`. On a held-out file, 97.2% of
  flags were really not the page (85.9% for 0.1.1 on the first file), with a miss
  rate of 3.3%.

- `examples/`: a polite httpx crawler with capped backoff, a Scrapy spider, a RAG
  filter and a LangChain loader. Tests run each one against a local server.
- Docs: Scrapy drops non-2xx responses before your callback, so the verdict check in
  `parse()` is what catches challenges served with a 200.
- CONTRIBUTING: the `--body-file` example is one line that works in PowerShell too.

## 0.1.1

- New rule: Amazon's 503 "automated access" notice is `rate_limited` (it was a
  generic `error`). It requires status 503, since Amazon's 404 pages carry the same
  contact address.
- Corpus: a real Akamai "Access Denied" from a large e-commerce site, the Amazon 503
  notice, and a full copy of the Alibaba punish page (the old one was cut short by a
  trimming bug in `capture`, fixed before 0.1.0).
- README no longer names the sites behind its examples.

## 0.1.0

First release.

- `inspect(status, headers, body, *, url=None, expect=None)` returns a `Verdict`:
  `kind`, `vendor`, `retryable`, `retry_after`, `evidence`, `confidence`.
- Vendor rules for Cloudflare, Akamai, DataDome, PerimeterX (HUMAN), AWS WAF and
  Alibaba, plus some sites' own block pages. Every rule is tested against a corpus of
  real pages and matches no healthy page in it.
- Status-code semantics, including `Retry-After` as seconds or an HTTP date.
- Low-confidence heuristics: empty body, login redirects, JavaScript-only shells,
  "Access Denied" and "Not Found" titles on a 200.
- `inspect_response()` and `inspect_response_async()` for httpx, requests, aiohttp
  and Scrapy responses.
- Scrapy downloader middleware: `gotblocked.contrib.scrapy.GotBlockedMiddleware`.
- `gotblocked check` and `gotblocked capture` commands.
