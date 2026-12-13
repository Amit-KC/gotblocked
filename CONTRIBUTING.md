# Contributing

The most useful contribution is a **captured page**: a block page `gotblocked`
misses, or a healthy page it wrongly flags. The test corpus in `tests/corpus/` is the
specification. Every rule is written against it, and CI checks every page in it.

## Set up

```
git clone https://github.com/Amit-KC/gotblocked
cd gotblocked
uv sync
uv run pytest
```

Before you open a pull request, run:

```
uv run ruff format
uv run ruff check
uv run pyright
uv run pytest
```

## Add a page to the corpus

### 1. Capture it

```
uv run gotblocked capture <url> --vendor <vendor> --category <challenge|healthy> --kind <kind>
```

- `--vendor`: the protection vendor whose page this is (`cloudflare`, `akamai`, ...),
  or `generic` for a site's own page.
- `--category`: `challenge` for anything that isn't the real page, `healthy` for the
  real page.
- `--kind`: the verdict `gotblocked` should return. Use `challenge` for something that
  can be passed (a captcha, a JS check) and `blocked` for a refusal with nothing to
  pass ("Access Denied"). A healthy page is always `ok`.

`capture` fetches the URL once with a plain client. If the block only appears in a
browser or in your own crawler, save the response there and pass it in:

```
uv run gotblocked capture "<url>" --vendor akamai --category challenge --kind blocked --body-file path/to/saved.html --status 403 --client "scrapling impersonate chrome"
```

Replace `<url>` with the page's real URL, and `path/to/saved.html` with the file you
saved. `--body-file` reads an existing file. The commands run through `uv run`
because `gotblocked` is installed in the project's virtual environment, not on your
`PATH`.

Always record the client with `--client`. The same URL can be fine for one client and
blocked for another.

Large pages are trimmed to their first 64 KB and last 16 KB. If the important text is
in the middle, keep it with `--keep-text "some marker"`.

### 2. Review it

Capture scrubs IP addresses, emails, embedded geolocation, cookies, IDs and tokens. It
also keeps only a short list of response headers. Scrubbing is best effort, so read
the `.html` and the `.meta.toml` before you commit:

- Search for your IP address, city, name, email and account details.
- If you captured while logged in, recapture logged out.
- If the page is challenged only some of the time, say so in `notes`, for example
  "challenged on 2 of 5 calls".

### 3. Check it

```
uv run gotblocked check tests/corpus/<vendor>/<category>/<name>.html
uv run pytest tests/test_corpus.py
```

If the verdict is wrong, that's the bug your page found. Open the pull request with the
page anyway, or fix it with a rule (below).

## Write a rule

Rules live in `src/gotblocked/rules/<vendor>.toml`. The format and the matchers are
described at the top of `src/gotblocked/engine.py`.

```toml
[[rule]]
id = "cloudflare-challenge"
vendor = "cloudflare"
kind = "challenge"
description = "Managed, JS or interactive challenge."

[rule.match]
any = [
  { header_matches = ["cf-mitigated", "^challenge$"] },
  { all = [
    { title_matches = "^Just a moment" },
    { body_contains = "/cdn-cgi/challenge-platform/" },
  ] },
]
```

Three principles:

1. **Match the challenge, not the vendor.** Vendor scripts, cookies and headers
   (`cf-ray`, `_pxAppId`, security SDK names) are on healthy pages too. A rule must name
   something only the challenge or block page has: its title, its captcha element, a
   header the vendor sends only when it blocks.
2. **Precision over recall.** Calling a healthy page blocked is worse than missing a
   block.
3. **No rule without pages.** CI checks that every rule matches at least one
   challenge page of its own vendor, and **no healthy page anywhere in the corpus**.
   A rule added without a captured page fails CI.

The matcher set is small on purpose, and every matcher added is permanent. Open an
issue before you propose a new one.

## Scope

`gotblocked` detects and reports. Pull requests that fetch, retry, solve challenges
or bypass protection won't be merged.
