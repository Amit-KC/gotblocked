# gotblocked

**HTTP 200 doesn't mean you got the page.**

Many failures arrive as `200 OK` with a full HTML body that isn't the page you asked
for. `gotblocked` tells you which one you got.

| What you get back | Status | What it really is | `kind` |
|---|---|---|---|
| Vendor bot check ("Just a moment...") | 200 or 403 | A challenge. Back off, retry later. | `challenge` |
| "Access Denied" from the edge | 403, 200, even 444 | A refusal. Retrying the same way won't help. | `blocked` |
| Captcha or slider "punish" page | 200 | Rate-limited by behaviour. Slow down. | `challenge` |
| "Please enable JavaScript" app shell | 200 | Needs a browser. Retrying won't help. | `js_required` |
| "Not found" page styled like a real one | 200 | A soft-404. Don't retry. | `soft_404` |
| A sign-in form, or a redirect to one | 200 | Gated content. | `login_wall` |
| The real page | 200 | Success. | `ok` |

```python
import httpx
from gotblocked import inspect_response

v = inspect_response(httpx.get(url))
print(v.kind, v.vendor, v.retryable)  # e.g. challenge cloudflare True
```

**It detects and reports. It never fetches, retries, solves or bypasses anything.**
It's a pure function with no dependencies: you keep your HTTP client and your retry
policy, and `gotblocked` tells your crawler when to slow down.

## Install

```
pip install gotblocked
```

Python 3.11 or newer. No dependencies.

## Usage

With the raw parts of any response:

```python
from gotblocked import inspect

v = inspect(status=403, headers={"cf-mitigated": "challenge"}, body=html)
```

`headers` can be a dict or a list of `(name, value)` pairs, and `body` can be `str`
or `bytes`. Two optional keyword arguments help with specific cases:

- `url=` and `requested_url=`: the final URL, and the one you asked for if the client
  followed redirects. Together they catch being sent to a login page.
  `inspect_response()` fills both in for you.
- `expect="json"`: for API calls. An HTML page where JSON was expected is reported as
  blocked, and a JSON body is never read as a block page (only compared with a
  baseline, if you give one: see below).

Or pass the response object from httpx, requests, aiohttp or Scrapy:

```python
from gotblocked import inspect_response, inspect_response_async

v = inspect_response(requests.get(url))

async with session.get(url) as resp:  # aiohttp
    v = await inspect_response_async(resp)  # reads the body for you
```

### The verdict

| Field | Meaning |
|---|---|
| `kind` | `ok`, `challenge`, `blocked`, `rate_limited`, `soft_404`, `js_required`, `login_wall`, `empty`, `gone`, `error` |
| `ok` | `True` when you got the page |
| `vendor` | `"cloudflare"`, `"akamai"`, `"datadome"`, `"perimeterx"`, `"aws_waf"`, `"cloudfront"`, `"imperva"`, `"alibaba"`, or `None` |
| `retryable` | Whether trying again later, more slowly, may succeed |
| `retry_after` | Seconds to wait, from a `Retry-After` header, or `None` |
| `evidence` | What matched, e.g. `("rule:cloudflare-challenge",)` or `("status:404",)` |
| `confidence` | `high` (status code or vendor rule) or `low` (generic heuristic) |

`evidence` is there so you can see why a page was flagged. Report a false positive
with it.

### Command line

```
$ gotblocked check https://example.com/some/page
challenge (cloudflare)  [high confidence]
retry     yes
evidence  rule:cloudflare-challenge
```

`check` takes a URL, a saved HTML file (with `--status` and `--header "Name: value"`)
or `-` for stdin, and `--json` for machine-readable output. It exits with 0 for the
page, 1 for not the page and 2 for an error.

### Soft-404s: per-site baselines

A made-up or deleted URL that answers 200 with a normal-looking page can't be caught
from one response. Compared with what the same site sends for a URL that surely
doesn't exist, it can. Fetch two reference pages, build a baseline, and pass it in:

```python
from gotblocked import Baseline, inspect_response

missing = client.get("https://shop.example/gotblocked-probe-7f3k")  # can't exist
real = client.get("https://shop.example/about")  # a real inner page
base = Baseline.learn(missing=[missing], real=[real])

v = inspect_response(client.get(url), baseline=base)  # soft_404 if it looks missing
```

It catches pages that look like the site's "not found" page, and requests sent to
the same place a made-up URL is sent (the homepage, a locale landing page). Use a
real **inner** page, not only the homepage: on many sites the homepage looks like the
missing page, and then the baseline stays silent rather than guess. The same goes
for sites that answer every URL with one app shell. gotblocked still fetches nothing:
you choose and fetch the reference pages, once per site.

On sites it was never tuned on, a baseline caught 70% of soft-404s with the homepage
as the real page and 92% with an inner page (19% without one), and called at most 1
of 267 real pages a soft-404. See
[EVALUATION.md](https://github.com/Amit-KC/gotblocked/blob/main/EVALUATION.md).

**APIs that quietly say no.** Many APIs answer 200 for an ID that doesn't exist:
`null`, `{}`, `{"resultCount": 0, "results": []}`, `{"status": 0}`. The same baseline,
built from API replies, catches them:

```python
missing = client.get("https://api.example/item/999999999")  # an ID that can't exist
real = client.get("https://api.example/item/8863")  # a real one
base = Baseline.learn(missing=[missing], real=[real])

v = inspect_response(client.get(f"https://api.example/item/{item}"), expect="json", baseline=base)
```

It compares the reply's shape, not its content: keys and value types, empty or
not, `null`, the value of status-like fields and whether counts are zero. Use it on
item endpoints (by ID or slug), not on searches: an empty search result is a valid
answer, and a baseline whose real sample is empty stays silent. On four public APIs
that answer 200 with a "no", it caught all 8 made-up IDs tested and flagged none of
8 real ones.

### Scrapy

```python
# settings.py
DOWNLOADER_MIDDLEWARES = {"gotblocked.contrib.scrapy.GotBlockedMiddleware": 585}
```

Every response gets its verdict in `response.meta["gotblocked"]`, and the stats count
`gotblocked/kind/<kind>` and `gotblocked/vendor/<vendor>`. Optional settings:

- `GOTBLOCKED_RETRY = True` retries retryable verdicts using Scrapy's own retry budget
  (`RETRY_TIMES`, `dont_retry`). Pair it with AutoThrottle or a download delay,
  because Scrapy retries immediately.
- `GOTBLOCKED_DROP = ["blocked", "gone"]` drops those pages with `IgnoreRequest`.
- `meta={"gotblocked_expect": "json"}` on a request marks it as an API call.

Scrapy drops non-2xx responses before your callback, so check the verdict in
`parse()`: that's where a challenge served with a 200 would otherwise become an item.
See [examples/](https://github.com/Amit-KC/gotblocked/tree/main/examples) for a full
spider, a polite httpx crawler and a RAG filter.

## How it decides

1. **Vendor rules.** Each rule names a specific challenge or block page. A vendor's
   page explains a 403 better than the status code does, so rules run first.
2. **Status code.** 404 and 410 are `gone`. 429, and 503 with `Retry-After`, are
   `rate_limited`. 408 and 5xx are retryable errors; other 4xx are not.
3. **Generic heuristics,** always `low` confidence: an empty body, a redirect to a
   login URL, a sign-in form served instead of the content (a password field, a sign-in
   title and little else to read), a page that asks for JavaScript and has almost
   nothing else to read, a JavaScript app shell with nothing but its title, and
   "Access Denied" or "Not Found" titles on a 200.

**Rules match the challenge, never the vendor.** Protection vendors load their
scripts on every page, healthy ones included. Cloudflare's
`/cdn-cgi/challenge-platform/` script is on many healthy pages, and an e-commerce
site's security SDK was on every one of its pages, healthy or not. One rule that
matched that SDK's name flagged 100% of the site's healthy pages as blocked. Its crawler
then charged a block penalty on every fetch and throttled itself forever. Every rule
here names the challenge page itself, and CI proves it matches no healthy page in the
corpus.

When unsure, `gotblocked` says `ok` or gives a `low` confidence verdict. Calling a
healthy page blocked is worse than missing a block.

**Measured on the open web:** on 21,837 Common Crawl pages it had never seen,
gotblocked 0.1.7 flagged 2.6%, and 98.1% of those flags really weren't the page. Of the
pages it called `ok`, 2.2% weren't the real page, mostly JavaScript shells, login walls
and error pages. Most pages are fine, so that 2.2% adds up: it caught about half of all
the pages that weren't real (0.1.2 caught about a quarter). Against 500 popular sites
fetched with a plain client, it caught 45 of 48 challenge and block pages (94%).
Method, numbers and limits are in [EVALUATION.md](https://github.com/Amit-KC/gotblocked/blob/main/EVALUATION.md).

It scans the first 64 KB of the body, plus the `<title>`. On the test pages a call
takes about 0.4 ms on average and 1.3 ms for the slowest 5%; large pages cost the
most (`benchmarks/bench_inspect.py`).

## Supported vendors

| Vendor | Detects | Test pages (blocked / healthy) |
|---|---|---|
| Cloudflare | Managed, JS and custom-designed challenges | 5 / 4 |
| Akamai | "Access Denied" and other edge-generated deny pages, WAF failover pages | 10 / 3 |
| DataDome | Captcha and interstitial pages, both loader variants | 6 / 1 |
| PerimeterX (HUMAN) | Press-and-hold captcha | 2 / 3 |
| AWS WAF | JS challenge and captcha | 1 / 3 |
| CloudFront | "Request blocked" pages | 1 / 0 |
| Imperva (Incapsula) | "Request unsuccessful" block pages | 2 / 1 |
| Alibaba | Slider-captcha "punish" page | 1 / 3 |

The rules also cover a hosting-level "One moment, please..." bot check, common on
small sites, a JavaScript proof-of-work challenge used by an anti-DDoS service, and some large sites' own block pages: a retailer's captcha and its
automated-access notice, a proof-of-work page, an in-house WAF challenge and two "you're a bot" pages. Healthy
pages from other protected sites guard against false positives.

Coverage grows one captured page at a time. Five vendors done well beats twenty done
badly.

## Limits

- **Soft-404s can't be seen from one response.** A per-site baseline (above) catches
  most of them. Sites that answer every URL, real or not, with the same app shell
  can't be told apart from their HTML at all.
- **Content loaded after the page mounts** (an empty product grid that fills in
  from an API) looks like a normal page.
- **Blocks can be intermittent and client-specific.** The same URL can be fine for
  one client and blocked for another, so a verdict describes one response.

## Contributing a block page

Found a block page `gotblocked` misses, or a healthy page it flags? Capture it:

```
gotblocked capture <url> --vendor cloudflare --category challenge --kind challenge
```

This saves a scrubbed copy of the page and its metadata to `tests/corpus/`. For a page
your crawler or browser saved, add `--body-file page.html --status 403 --client "..."`.
Review the page for anything personal, then open a pull request. See
[CONTRIBUTING.md](https://github.com/Amit-KC/gotblocked/blob/main/CONTRIBUTING.md).

## License

MIT
