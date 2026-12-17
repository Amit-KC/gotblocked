"""Command line: `gotblocked check` and `gotblocked capture`."""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

from gotblocked import __version__
from gotblocked.capture import (
    CATEGORIES,
    DEFAULT_USER_AGENT,
    FETCH_CLIENT,
    KINDS,
    CaptureError,
    Response,
    build_fixture,
    default_name,
    fetch,
    write_fixture,
)
from gotblocked.core import inspect
from gotblocked.verdict import Verdict


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except CaptureError as err:
        print(f"gotblocked: error: {err}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gotblocked", description="Tell whether an HTTP response is really the page."
    )
    parser.add_argument("--version", action="version", version=f"gotblocked {__version__}")
    sub = parser.add_subparsers(required=True, metavar="command")

    chk = sub.add_parser(
        "check",
        help="tell whether a page (file or URL) is really the page",
        description=(
            "Print the verdict for a URL (fetched once), a saved file, or '-' for stdin. "
            "A corpus fixture's .meta.toml next to the file supplies its status and headers. "
            "Exit status: 0 the page, 1 not the page, 2 error."
        ),
    )
    chk.add_argument("target", help="http(s) URL, file path, or - for stdin")
    chk.add_argument("--status", type=int, help="status for a file (default: 200)")
    chk.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="'NAME: VALUE'",
        help="a response header for a file (repeatable)",
    )
    chk.add_argument("--url", help="the page's final URL, for a file")
    chk.add_argument("--expect", choices=("html", "json"), help="what the endpoint should return")
    chk.add_argument("--json", action="store_true", help="print the verdict as JSON")
    chk.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    chk.add_argument("--timeout", type=float, default=30.0, help="seconds (default: 30)")
    chk.set_defaults(func=_check)

    cap = sub.add_parser(
        "capture",
        help="save a response as a test corpus fixture",
        description=(
            "Fetch URL once (or read --body-file) and save a scrubbed fixture: "
            "<corpus>/<vendor>/<category>/<name>.html and .meta.toml. "
            "Review both files and fill in [expected] before committing."
        ),
    )
    cap.add_argument("url", help="the page URL (recorded in the metadata even with --body-file)")
    cap.add_argument(
        "--vendor",
        required=True,
        help="protection vendor folder, e.g. cloudflare, akamai, datadome; 'generic' for none",
    )
    cap.add_argument("--category", required=True, choices=CATEGORIES)
    cap.add_argument(
        "--kind",
        choices=KINDS,
        help="expected verdict kind; healthy defaults to ok, otherwise left for you to fill in",
    )
    cap.add_argument("--name", help="fixture file name (default: <host>-<yyyymmdd>)")
    cap.add_argument("--corpus", type=Path, default=Path("tests/corpus"), help="corpus folder")
    cap.add_argument(
        "--keep-header",
        action="append",
        default=[],
        metavar="NAME",
        help="also keep this response header (repeatable); cookies are never kept",
    )
    cap.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    cap.add_argument(
        "--client",
        help=(
            "what fetched the page, e.g. 'curl', 'scrapling impersonate chrome', "
            "'chrome 131 (manual)', 'commercial scraping API' "
            f"(default when capture fetches: {FETCH_CLIENT!r})"
        ),
    )
    cap.add_argument("--timeout", type=float, default=30.0, help="seconds (default: 30)")
    cap.add_argument(
        "--body-file",
        type=Path,
        help="don't fetch; use this saved HTML file (e.g. saved from a browser) as the body",
    )
    cap.add_argument(
        "--status", type=int, default=200, help="status to record with --body-file (default: 200)"
    )
    cap.add_argument(
        "--no-trim", action="store_true", help="keep the whole page (default: trim large pages)"
    )
    cap.add_argument(
        "--keep-text",
        action="append",
        default=[],
        metavar="TEXT",
        help="when trimming, also keep the text around each match of TEXT (repeatable)",
    )
    cap.add_argument("--force", action="store_true", help="overwrite an existing fixture")
    cap.set_defaults(func=_capture)
    return parser


def _check(args: argparse.Namespace) -> int:
    try:
        status, headers, body, url, requested = _check_input(args)
    except (CaptureError, OSError, ValueError, tomllib.TOMLDecodeError) as err:
        print(f"gotblocked: error: {err}", file=sys.stderr)
        return 2
    verdict = inspect(status, headers, body, url=url, requested_url=requested, expect=args.expect)
    print(json.dumps(verdict_dict(verdict, status)) if args.json else format_verdict(verdict))
    return 0 if verdict.ok else 1


def _check_input(
    args: argparse.Namespace,
) -> tuple[int, list[tuple[str, str]], bytes, str | None, str | None]:
    """(status, headers, body, final url, requested url) for the target."""
    target: str = args.target
    headers = [_parse_header(h) for h in args.header]
    if target.startswith(("http://", "https://")):
        resp = fetch(target, user_agent=args.user_agent, timeout=args.timeout)
        return resp.status, resp.headers + headers, resp.body, resp.final_url, resp.url
    if "://" in target:
        raise ValueError(f"only http(s) URLs can be fetched, not {target!r}")

    if target == "-":
        return args.status or 200, headers, sys.stdin.buffer.read(), args.url, None
    path = Path(target)
    body = path.read_bytes()
    status, url, requested = args.status, args.url, None
    meta_path = path.with_name(path.stem + ".meta.toml")
    if meta_path.exists():  # a corpus fixture: use its recorded response
        meta = tomllib.loads(meta_path.read_text("utf-8"))
        source = meta.get("source", {})
        status = status or source.get("status")
        url = url or source.get("final_url") or source.get("url")
        requested = source.get("url")
        headers = [(str(k), str(v)) for k, v in meta.get("headers", {}).items()] + headers
    return status or 200, headers, body, url, requested


def _parse_header(text: str) -> tuple[str, str]:
    name, sep, value = text.partition(":")
    if not sep or not name.strip():
        raise ValueError(f"--header must look like 'Name: value', not {text!r}")
    return name.strip(), value.strip()


def verdict_dict(verdict: Verdict, status: int) -> dict[str, object]:
    return {
        "ok": verdict.ok,
        "kind": verdict.kind.value,
        "vendor": verdict.vendor,
        "retryable": verdict.retryable,
        "retry_after": verdict.retry_after,
        "confidence": verdict.confidence.value,
        "evidence": list(verdict.evidence),
        "status": status,
    }


def format_verdict(verdict: Verdict) -> str:
    head = verdict.kind.value
    if verdict.vendor:
        head += f" ({verdict.vendor})"
    lines = [f"{head}  [{verdict.confidence.value} confidence]"]
    if not verdict.ok:
        retry = "yes" if verdict.retryable else "no"
        if verdict.retry_after is not None:
            retry += f", after {verdict.retry_after:g}s"
        lines.append(f"retry     {retry}")
    lines.append(f"evidence  {', '.join(verdict.evidence)}")
    return "\n".join(lines)


def _capture(args: argparse.Namespace) -> int:
    url: str = args.url
    body_file: Path | None = args.body_file
    user_agent: str | None
    if body_file is not None:
        try:
            body = body_file.read_bytes()
        except OSError as err:
            raise CaptureError(f"can't read {body_file}: {err}") from err
        response = Response(url=url, final_url=url, status=args.status, headers=[], body=body)
        user_agent = None
        client: str | None = args.client
    else:
        user_agent = args.user_agent
        client = args.client or FETCH_CLIENT
        response = fetch(url, user_agent=args.user_agent, timeout=args.timeout)

    fixture = build_fixture(
        response,
        vendor=args.vendor,
        category=args.category,
        kind=args.kind,
        keep_headers=args.keep_header,
        user_agent=user_agent,
        client=client,
        trim=not args.no_trim,
        keep_text=args.keep_text,
    )
    html_path, meta_path = write_fixture(
        fixture,
        corpus=args.corpus,
        vendor=args.vendor,
        category=args.category,
        name=args.name or default_name(url),
        force=args.force,
    )

    print(f"status   {response.status}  ({response.final_url})")
    print(f"saved    {html_path}")
    print(f"         {meta_path}")
    print(f"scrubbed {fixture.report.summary()}")
    for warning in fixture.warnings:
        print(f"note     {warning}")
    if args.kind is None and args.category != "healthy":
        print("todo     set [expected] kind in the .meta.toml")
    if client is None:
        print("todo     record what fetched the page: re-run with --client, or add client = ...")
    print("review   check the .html for anything personal before committing")
    return 0
