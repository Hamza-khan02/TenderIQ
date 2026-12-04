"""Block detection and the download layer over real HTTP (local server)."""
import pytest

from app.acquisition.blocking import classify
from app.acquisition.fetcher import DGFetcher, proxy_for
from app.engine import make_settings
from tests.docfixtures import CAPTCHA_PAGE, LocalServer, scanned_pdf


def test_classify_variants():
    assert classify(202, b"", "text/html", {"x-amzn-waf-action": "challenge"}).kind == "bot_challenge"
    assert classify(403, b"<html>x</html>", "text/html", {"cf-mitigated": "challenge"}).kind == "bot_challenge"
    assert classify(200, CAPTCHA_PAGE, "text/html").kind == "captcha"
    assert classify(429, b"").kind == "rate_limited"
    assert classify(451, b"").kind == "geo_blocked"
    assert classify(403, b"<html>This content is not available in your country</html>", "text/html").kind == "geo_blocked"
    assert classify(403, b"<html>Access Denied</html>", "text/html").kind == "waf_blocked"
    assert classify(202, b"").kind == "bot_challenge"
    assert classify(200, b"%PDF-1.7 ...", "application/pdf").kind == "ok"


def test_proxy_routing(monkeypatch):
    monkeypatch.setenv("DG_SOURCE_PROXIES", '{"ireps.gov.in": "http://in-proxy:3128"}')
    assert proxy_for("https://www.ireps.gov.in/x.pdf") == "http://in-proxy:3128"
    assert proxy_for("https://ted.europa.eu/x") is None


@pytest.fixture()
def server():
    routes = {
        "/nit.pdf": (200, "application/pdf", scanned_pdf(["NOTICE INVITING TENDER"]), {}),
        "/spec.pdf": (200, "application/pdf", CAPTCHA_PAGE, {}),         # "PDF" link that serves a CAPTCHA
        "/forbidden.pdf": (403, "text/html", b"<html>Access Denied</html>", {}),
        "/slow.pdf": (429, "text/plain", b"too many", {}),
        "/challenge.pdf": (202, "text/html", b"", {"x-amzn-waf-action": "challenge"}),
    }
    with LocalServer(routes) as srv:
        yield srv


def test_fetch_checked_over_real_http(server):
    settings = make_settings(offline=False, download_retries=1)
    fetcher = DGFetcher(settings)
    try:
        ok, verdict = fetcher.fetch_checked(server.url("/nit.pdf"))
        assert ok.ok and verdict.kind == "ok" and ok.path.read_bytes().startswith(b"%PDF")
        blocked, verdict = fetcher.fetch_checked(server.url("/spec.pdf"))
        assert verdict.kind == "captcha" and not blocked.ok
        assert not fetcher.cache_path(server.url("/spec.pdf")).exists()     # block page not kept in the cache
        assert fetcher.fetch_checked(server.url("/forbidden.pdf"))[1].kind == "waf_blocked"
        assert fetcher.fetch_checked(server.url("/challenge.pdf"))[1].kind == "bot_challenge"
    finally:
        fetcher.close()
