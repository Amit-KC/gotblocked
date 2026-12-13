# Test corpus

Real responses that `gotblocked` must classify correctly.

```
<vendor>/challenge/<name>.html + <name>.meta.toml   not the real page (challenge, soft-404, ...)
<vendor>/healthy/<name>.html   + <name>.meta.toml   the real page, served by a protected site
generic/...                                         cases with no vendor (soft-404, JS shell, ...)
```

Add a fixture with:

```
gotblocked capture <url> --vendor cloudflare --category challenge --kind challenge
```

or, for a page saved from a browser or your own crawler, add
`--body-file page.html --status 403 --client "scrapling impersonate chrome"`.
Record the client: the same URL can be fine for one client and blocked for another.

`--kind` is the expected verdict. Use `challenge` for something that can be passed
(captcha, JS check) and `blocked` for a refusal with nothing to pass ("Access Denied").

Capture trims large pages to their first 64 KB and last 16 KB (`--no-trim` to keep
the whole page). If the page's important text is in the middle, keep it with
`--keep-text captcha` (repeatable).

Before committing:

1. Read the `.html`. Capture scrubs IPs, emails, IDs, tokens and embedded
   geolocation, but it can miss things. Remove anything personal.
2. Fill in `[expected]` in the `.meta.toml` if `--kind` wasn't given.

Healthy pages matter as much as challenge pages: they are what keeps a rule from
flagging every page on a site.
