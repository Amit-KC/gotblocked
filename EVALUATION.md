# Evaluation

The test corpus in `tests/corpus/` is a regression suite: every page is a hand-picked
case a rule must get right. It can't tell you how gotblocked does on the open web.
This file can.

## Headline

On 21,837 pages from a Common Crawl file no version of gotblocked had seen, 0.1.7
flagged **2.6%** of pages. **98.1%** of those flags really weren't the page (95% CI
96.6–98.9%). Of the pages it called `ok`, **2.2%** weren't the page (95% CI 1.2–3.9%).

That 2.2% is a share of the `ok` pages, not of the bad ones. Most pages are fine, so it
still adds up: roughly 470 missed against 566 caught. So 0.1.7 caught **about half**
of all the pages that weren't the page (roughly 41–69%, from the interval above). See
[0.1.7 on a third file](#017-on-a-third-file).

The earlier measurement, of 0.1.2 on a second held-out file, flagged 1.0% of pages,
with 97.2% of flags right (95% CI 94.1–98.7%) and 3.3% of `ok` pages not the page
(95% CI 1.8–6.0%). That version caught only **about a quarter** of the bad pages
(roughly 14–35%). The checks added since are what changed it.

## How it was measured

1. **Data.** Three WARC files from Common Crawl's November 2026 crawl
   (`CC-MAIN-2026-47`), each picked at random with a fixed seed from different crawl
   segments. Each holds about 22,000 responses. Common Crawl is close to a random
   sample of the ordinary web, so it measures how often gotblocked flags pages in the
   wild and how often those flags are right.
   - **File 1** (`...-00900.warc.gz`): 21,733 HTML pages. Used to find problems, and
     two heuristics were fixed because of what it showed.
   - **File 2** (`...-00501.warc.gz`): 21,791 HTML pages. **Held out**: no code was
     changed after looking at it, so it gives the honest number for the fixed code.
     Later checks were then designed by looking at files 1 and 2.
   - **File 3** (`...-00190.warc.gz`): 21,837 HTML pages, scored with 0.1.7. **Held
     out** from every version: picked and run after 0.1.7 was released, with no code
     changed during the run.
2. **Run.** `benchmarks/eval_commoncrawl.py` gives every HTML page a verdict and
   saves every flagged page plus a random sample of 300 `ok` pages (500 for file 3,
   for a tighter miss rate).
3. **Label.** Every flagged page and every sampled page was labelled with what it
   really is (`ok`, `challenge`, `js_required`...), from its readable text, title and
   URL. Labels record the true kind, not "right or wrong", so the same labels score
   any version. Sampled `ok` pages with little text or warning words (error, verify,
   JavaScript, loading...) were read one by one; the rest, with plenty of readable
   text and no warning signs, were checked more quickly, so the miss rates may be
   slightly low.
4. **Score.** `benchmarks/label.py --report`. Intervals are 95% Wilson intervals.

The labels are published in [`benchmarks/labels/`](benchmarks/labels/), with a note
on every borderline call, so anyone can check or redo them. Pages too unclear to call
(7 in file 1, 2 in file 2, 6 in file 3: parked domains and title-only pages) are left
out.

## Results

| | 0.1.1 on file 1 | Fixed, on file 1 | **Fixed, on file 2 (held out)** |
|---|---|---|---|
| Pages flagged | 200 (0.92%) | 169 (0.78%) | 217 (1.00%) |
| Flags that really weren't the page | 85.9% (80.3–90.0%) | 97.6% (94.0–99.1%) | **97.2% (94.1–98.7%)** |
| Flags with exactly the right kind | 83.3% (77.5–87.9%) | 94.6% (90.1–97.2%) | **92.6% (88.3–95.4%)** |
| Miss rate (`ok` pages that weren't the page) | 5.1% (3.1–8.2%) | 5.1% (3.1–8.2%) | **3.3% (1.8–6.0%)** |

The middle column is optimistic: the two fixes were designed by looking at file 1 and
then measured on it. The held-out column is the one to quote. It came out close to
the middle one, so the fixes carry over to pages they weren't designed on.

The fixes (see the changelog) removed 30 flags on file 1: 24 false alarms, and 6 real
login walls that encode their return address in a way the new check doesn't
recognise.

**By check, held-out file:**

| Evidence | Right | Notes |
|---|---|---|
| `heuristic:empty-body` | 87/87 | |
| `heuristic:login-url` | 43/43 | |
| `heuristic:not-found-title` | 13/13 | |
| `rule:alibaba-punish` | 5/5 | alibaba.com, 1688 and Youku |
| `heuristic:javascript-shell` | 51/66 | 9 of the 15 are bot challenges, flagged as the wrong kind; 5 are real pages with a JavaScript banner |
| `heuristic:denied-title` | 1/2 | a real page whose title starts with "Forbidden" |

Every vendor-rule hit in both files was a real challenge. In file 1, Common Crawl's
own crawler was served Walmart's "Robot or human?" page and an Alibaba punish page,
and stored them as ordinary pages.

## What it misses

Across both files, 25 of 594 sampled `ok` pages weren't the real page:

- **Bot challenges with no vendor rule yet (10).** Most common: "One moment, please...
  Please wait while your request is being verified", a hosting-level check used by
  many small sites (8 pages across both files). Also a Chinese WAF verification
  page and a JavaScript cookie challenge from free web hosts.

  **Since added:** an `app-shell` heuristic for silent app shells: a JavaScript
  framework page with nothing but its title. Rescored on the labelled samples it
  catches 7 of the 12 shells missed above and flags none of the 569 labelled real
  pages; on the full files it flags about 0.9% of pages, and 49 of 50 checked were
  app shells. (0.1.4 and 0.1.5 shipped a faster version of it that counted script
  code as text and flagged 28 fewer of these pages; fixed in 0.1.6.)

  **Also added:** login walls served with a 200: a sign-in form at the URL asked for,
  instead of the content. About 8% of all pages have a password field (header and
  modal logins), so it also takes sign-in wording in the title and at most 3,000
  characters of readable text. On the two files it flags 61 pages, all of them
  sign-in walls when checked (forum logins, "Login Required" pages, single sign-on);
  a wider login-URL pattern (`login.php`, `wp-login.php`, `/sign_in`) catches 23 more.
  With these checks, about 1.7% of the random `ok` samples are still not the page
  (from 3.3–5.1%). Its thresholds were chosen by looking at both files, so that
  number isn't a held-out measurement.

  **Also added:** a `one-moment-please` rule. Over *every* page of both files, not
  just the samples, it matches 510 pages in file 1 (2.3%) and 77 in file 2, all of
  them this exact challenge. The tables above predate it. A third file measures the
  miss rate with all of these checks: see [0.1.7 on a third file](#017-on-a-third-file).
- **JavaScript shells (12).** Some ask for JavaScript in other languages; most are app
  shells with no notice at all, which one response can't reveal.
- **Error pages served with a 200 (2):** "Site is undergoing maintenance" and
  "something went wrong".
- **1 F5 BIG-IP "Request Rejected"** page served with a 200.

Known false alarms worth fixing: the "Access Denied"/"Forbidden" title check matches
any title that *starts* with those words, and the JavaScript-shell check fires on
real pages whose only JavaScript mention is a banner or a comments widget.

## 0.1.7 on a third file

A third file, picked at random after 0.1.7 was released and scored with no code
changed, gives the held-out number for the checks added since 0.1.2.

| | 0.1.2, file 2 | **0.1.7, file 3** |
|---|---|---|
| HTML pages | 21,791 | 21,837 |
| Pages flagged | 217 (1.0%) | **577 (2.6%)** |
| Flags that really weren't the page | 97.2% (94.1–98.7%) | **98.1% (96.6–98.9%)** |
| Flags with exactly the right kind | 92.6% (88.3–95.4%) | **93.8% (91.5–95.5%)** |
| `ok` pages that weren't the page | 3.3% (1.8–6.0%) | **2.2% (1.2–3.9%)**, 11 of 494 |
| All pages that weren't the page, caught | about 23% (14–35%) | **about 55% (41–69%)** |

The last row is an estimate: the flags caught, against the `ok` pages times the miss
rate (566 caught, about 470 missed).

**By check, file 3:**

| Evidence | Right | Notes |
|---|---|---|
| `heuristic:app-shell` | 208/212 | 2 soft-404s and a bot check, flagged as the wrong kind; 1 real iframe widget |
| `rule:one-moment-please` | 136/136 | |
| `heuristic:empty-body` | 73/73 | |
| `heuristic:javascript-shell` | 39/69 | 22 bot checks flagged as the wrong kind (16 of them Scribd's "Client Challenge"); 8 real pages with a JavaScript notice |
| `heuristic:login-url` | 54/54 | |
| `heuristic:sign-in-form` | 18/18 | |
| `heuristic:not-found-title` | 8/9 | a real page with an nginx "404 Not Found" block at the top |
| `rule:perimeterx-captcha` | 3/3 | Walmart's "Robot or human?" |
| `rule:amazon-captcha` | 0/1 | a site's own review form, whose code comment mentions `/validatecaptcha` |
| `heuristic:denied-title` | 1/1 | |
| `rule:jhash-pow-challenge` | 1/1 | |

The one vendor-rule false alarm is the first in three files: the rule matches a URL
path, and the page only mentioned it in a comment. It needs tightening.

**What 0.1.7 missed** (11 of 494 sampled `ok` pages):

- **JavaScript shells (4):** two Google Drive file viewers, a "Loading" shell and an app
  shell with no text, no title and no framework marker.
- **Login walls and paywalls (3):** "Sign in to view this page", a course lesson
  showing only a login form, and a paywalled post.
- **Error pages served with a 200 (2):** "Site is undergoing maintenance" and a
  `phpinfo()` test page at a product URL.
- **Block pages (2):** Imperva's "Request unsuccessful. Incapsula incident ID", which
  has no rule yet, and a "You have been blocked" page.

**Since added**, from what this file showed: an `imperva` rule for that block page,
and a tighter `amazon-captcha` rule that no longer matches a mention of
`/validateCaptcha` in a site's own code. Over every page of the three files, the
Imperva rule flags 41 pages (12, 12 and 17), all of them this block page, and the
Amazon change removes the one false alarm and nothing else. The tables above are for
0.1.7 without them; numbers that include them are optimistic for this file, and the
next unseen file will measure them.

## Recall on real blocks: a sweep of popular sites

Common Crawl's crawler is rarely blocked, so it can't show how many vendor challenges
gotblocked misses. For that, `benchmarks/sweep_top_sites.py` fetched the top 500
sites of the Tranco list (`N4J7W`, 18 December 2026) from a home connection with a
plain client that names itself: the homepage and one made-up page per site, honouring
robots.txt, at most three requests a site. 577 pages came back (181 sites had no
reachable robots.txt, mostly infrastructure domains with no website; 54 pages were
disallowed by robots.txt).

Every flag and every small or suspicious `ok` page was reviewed; large `ok` pages
with plenty of readable text were accepted after automatic checks.

| | 0.1.2 |
|---|---|
| Challenge and block pages encountered | 48 |
| Reported as not the page | **45 (94%)** |
| Of the vendor pages, named with the right vendor | 25 of 29 |
| False alarms from vendor rules | 0 |
| Made-up pages answered with a 200 (soft-404s) caught | 9 of 65 (14%) |

- **Rules held up on healthy pages.** reCAPTCHA, Turnstile, Cloudflare's
  challenge-platform script and Akamai scripts were on dozens of healthy homepages
  (Discord, OpenAI, Walmart, Cisco...), and none of them was flagged.
- **The 3 misses** were Bilibili's own captcha page and a JavaScript proof-of-work
  challenge on two Russian registrars. **The 4 pages without their vendor** were a
  newer DataDome variant, two Akamai edge-generated deny pages with custom designs,
  and CloudFront's "Request blocked" page. Rules for all of these were added after
  the sweep, in 0.1.3, so the table above is for 0.1.2.
- **Soft-404s are the weak spot.** 56 of 65 made-up pages that answered with a 200
  look like normal pages from one response. Comparing against a known-missing page
  of the same site is the planned fix.
- **One sweep from one place.** Which sites challenge a client depends on its IP
  address and network; a datacenter client would see more challenges.

## Soft-404s: per-site baselines

A `Baseline` learns what a site sends for a URL that can't exist, then calls pages
that look like it `soft_404`. `benchmarks/eval_baseline.py` scores it on sweeps that
fetch, per site, the homepage, two made-up URLs and real inner pages (from the
site's sitemap, else the homepage's links). A baseline is learned from the first
made-up URL plus one real page, then tested on what it hasn't seen: the second
made-up URL (when it answers 2xx it's a soft-404 and should be caught) and every
other real page (which must stay `ok`).

Two sweeps, from a home connection, on 18 December 2026:

- **Tuning:** the 241 sites of the top-500 sweep whose homepage loaded. The redirect
  rule was generalised and refined by looking at this one, so its numbers are
  optimistic.
- **Held out:** Tranco ranks 501–1,000, with every site from earlier sweeps excluded:
  385 sites, 1,059 pages, real pages from sitemaps. Nothing was tuned on it.

| Real page used | Soft-404s caught (held out) | Without a baseline | Real pages called soft-404 (held out) |
|---|---|---|---|
| Homepage | **30 of 43 (70%)** | 8 (19%) | 3 of 267 |
| An inner page | **11 of 12 (92%)** | 2 | 1 of 135 |

On the tuning sweep: 52 of 62 (84%) with the homepage, 14 of 17 with an inner page.

The flags on real pages, one by one: `linode.com/404/` is the site's own 404 page,
listed in its sitemap, so `soft_404` is right; Disney+ sends every URL to a "not
available in your region" page from where the sweep ran, so it isn't the real page,
only the wrong kind (a geo-block); and `squarespace.com/offers/rei`, an almost empty
offer page sharing over 85% of its text with the site's 404 page, may be a real
false alarm. That's at most 1 in 267.

- **Use an inner page as the real page.** On many sites the homepage looks like the
  missing page, and the baseline then stays silent: 82 of the held-out baselines
  built from the homepage did.
- **The misses** are mostly sites that answer every URL with the same app shell
  (staying silent there is the safe choice) and made-up URLs already reported as
  something else (a challenge, an app shell).
- **The samples are small.** 30 of 43 has a 95% interval of roughly 55–82%, and 11 of
  12 roughly 65–99%. The similarity thresholds (0.85) are not yet tuned on data.

## APIs that answer 200 with a "no"

`benchmarks/eval_json_baseline.py` learns a baseline per API from one real ID and
one made-up ID, then tests two other real IDs (which must stay `ok`) and two other
made-up IDs (which should be `soft_404`). Run live on 18 December 2026:

| API | Reply for a made-up ID | Made-up IDs caught | Real IDs called soft-404 |
|---|---|---|---|
| Hacker News items | `null` | 2 of 2 | 0 of 2 |
| iTunes lookup | `{"resultCount":0,"results":[]}` | 2 of 2 | 0 of 2 |
| archive.org metadata | `{}` | 2 of 2 | 0 of 2 |
| Open Food Facts | `{"status":0,"status_verbose":"no code or invalid code"}` | 2 of 2 | 0 of 2 |
| REST Countries | the same error for every ID (it now needs a key) | silent, by design | silent |

Many other APIs (npm, PyPI, OpenLibrary, dummyjson, jsonplaceholder, SWAPI) answer a
made-up ID with a 404, which the status code already reports as `gone`.

This is a small sample: four APIs, 8 made-up and 8 real IDs. It shows the approach
works on real replies, not how often it fails. A first version counted the value
of `"code"` as a status, but in Open Food Facts it's the product's barcode, so two
"not found" replies looked different; status values containing digits are now
ignored.

## Limits

- **Three WARC files and one labeller.** Treat the numbers as an early measurement,
  not a final one. The third file's sample is larger (500 `ok` pages), but the miss
  rate still rests on 11 pages.
- **Common Crawl is rarely blocked.** Its crawler is polite and widely allowed, so
  vendor challenges are rare in those files. Recall on real blocks comes from the
  much smaller sweep above.
- **Pages are judged from their text.** Pages that only make sense rendered (images,
  apps) were the hardest calls, and most of the "unsure" pages are of that kind.

## Reproduce it

```
BASE=https://data.commoncrawl.org/crawl-data/CC-MAIN-2026-47/segments
curl -O $BASE/1793958567688.53/warc/CC-MAIN-20261112215553-20261113005553-00501.warc.gz
uv run python benchmarks/eval_commoncrawl.py CC-MAIN-20261112215553-20261113005553-00501.warc.gz --out .eval/run2 --seed 2
uv run python benchmarks/label.py .eval/run2 --report --labels benchmarks/labels/CC-MAIN-2026-47-00501.jsonl
```

File 1 is `$BASE/1793958567133.5/warc/CC-MAIN-20261107185620-20261107215620-00900.warc.gz`,
run with the default seed and scored with `benchmarks/labels/CC-MAIN-2026-47-00900.jsonl`.
File 3 is `$BASE/1793958567408.73/warc/CC-MAIN-20261110112238-20261110142238-00190.warc.gz`,
run with `--seed 3 --sample-ok 500` and scored with
`benchmarks/labels/CC-MAIN-2026-47-00190.jsonl`.
