import io
import json
from pathlib import Path

import pytest

from gotblocked.cli import main

CORPUS = Path(__file__).parent / "corpus"


def test_check_fixture_uses_its_meta(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["check", str(CORPUS / "cloudflare/challenge/npmjs-home.html")])
    out = capsys.readouterr().out
    assert code == 1
    assert out.splitlines()[0] == "challenge (cloudflare)  [high confidence]"
    assert "rule:cloudflare-challenge" in out


def test_check_healthy_fixture_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", str(CORPUS / "akamai/healthy/nike-home.html")]) == 0
    assert capsys.readouterr().out.startswith("ok  [high confidence]")


def test_check_plain_file_with_status_and_headers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    page = tmp_path / "saved.html"
    page.write_text("<title>Just a moment...</title>")
    code = main(["check", str(page), "--status", "429", "--header", "Retry-After: 30", "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert result == {
        "ok": False,
        "kind": "rate_limited",
        "vendor": None,
        "retryable": True,
        "retry_after": 30.0,
        "confidence": "high",
        "evidence": ["status:429"],
        "status": 429,
    }


def test_check_stdin_expect_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Stdin:
        buffer = io.BytesIO(b"<html><title>Shop</title></html>")

    monkeypatch.setattr("sys.stdin", Stdin)
    assert main(["check", "-", "--expect", "json"]) == 1
    assert "expect:json-got-html" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["check", "no-such-file.html"], "no-such-file.html"),
        (["check", "-", "--header", "no colon"], "Name: value"),
        (["check", "ftp://example.com/"], "only http(s) URLs"),
    ],
)
def test_check_errors_exit_two(
    args: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(args) == 2
    assert message in capsys.readouterr().err
