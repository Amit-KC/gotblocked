"""Command line: `gotblocked capture`."""

from __future__ import annotations

import argparse
import sys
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
