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

or, for a page saved from a browser, add `--body-file page.html --status 403`.

Before committing:

1. Read the `.html`. Capture scrubs IPs, emails, IDs and tokens, but it can miss
   things. Remove anything personal.
2. Trim the page to what matters if it's large.
3. Fill in `[expected]` in the `.meta.toml`.

Healthy pages matter as much as challenge pages: they are what keeps a rule from
flagging every page on a site.
