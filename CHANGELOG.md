# Changelog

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
