"""Recognise when a portal blocked an automated request instead of serving content.

This module only *detects* blocks so the record can be routed to a person (manual queue) or
to an official data feed. It never tries to solve, bypass or evade a CAPTCHA or bot check.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

CAPTCHA = re.compile(
    r"g-recaptcha|recaptcha/api|hcaptcha\.com|h-captcha|cf-turnstile|challenges\.cloudflare\.com|"
    r"cf-chl-|__cf_chl|captcha|verify (that )?you are (a )?human|are you a robot|i'?m not a robot|"
    r"prove you are human|security check|bot detection|ddos-guard", re.I)
GEO = re.compile(
    r"not available in your (country|region)|unavailable in your (country|region)|access (is )?restricted "
    r"(from|to) (your|certain) (country|region|location)|geo.?block|your country is blocked|"
    r"only accessible from|outside (india|the uk|the european union)", re.I)
WAF = re.compile(r"access denied|request blocked|forbidden|web application firewall|incapsula|akamai|"
                 r"the requested url was rejected|support id", re.I)
JS_CHALLENGE = re.compile(r"awswaf|AwsWafIntegration|challenge\.js|cf-browser-verification|jschl|"
                          r"checking your browser|enable javascript and cookies to continue", re.I)


@dataclass
class BlockVerdict:
    kind: str           # ok | captcha | geo_blocked | waf_blocked | rate_limited | bot_challenge | server_error | not_found
    detail: str = ""

    @property
    def blocked(self) -> bool:
        return self.kind in ("captcha", "geo_blocked", "waf_blocked", "rate_limited", "bot_challenge")


def classify(status: int | None, body: bytes | str | None = b"", content_type: str = "",
             headers: dict | None = None) -> BlockVerdict:
    """Classify an HTTP response. ``body`` may be truncated (first ~64 KB is enough)."""
    text = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else (body or "")
    text = text[:65536]
    lowered = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    waf_action = lowered.get("x-amzn-waf-action", "")
    if waf_action in ("captcha",):
        return BlockVerdict("captcha", "AWS WAF CAPTCHA")
    if waf_action in ("challenge", "block"):
        return BlockVerdict("bot_challenge" if waf_action == "challenge" else "waf_blocked",
                            f"AWS WAF action '{waf_action}'")
    if lowered.get("cf-mitigated") == "challenge":
        return BlockVerdict("bot_challenge", "Cloudflare challenge")
    if status == 429:
        return BlockVerdict("rate_limited", "HTTP 429 Too Many Requests")
    if status == 451:
        return BlockVerdict("geo_blocked", "HTTP 451 Unavailable For Legal Reasons")
    if status == 202 and not text.strip():
        # an empty 202 is how several portals answer automated clients while a JS challenge runs
        return BlockVerdict("bot_challenge", "HTTP 202 with empty body (JavaScript/bot challenge)")
    looks_html = "html" in (content_type or "").lower() or text.lstrip()[:15].lower().startswith(("<!doctype", "<html"))
    if looks_html or status in (401, 403, 503):
        if CAPTCHA.search(text):
            return BlockVerdict("captcha", "CAPTCHA / human verification page")
        if JS_CHALLENGE.search(text):
            return BlockVerdict("bot_challenge", "JavaScript bot challenge page")
        if GEO.search(text):
            return BlockVerdict("geo_blocked", "page says the content is not available from this location")
        if status in (401, 403):
            return BlockVerdict("waf_blocked", f"HTTP {status}" + (" (firewall page)" if WAF.search(text) else ""))
    if status == 404:
        return BlockVerdict("not_found", "HTTP 404")
    if status is not None and status >= 500:
        return BlockVerdict("server_error", f"HTTP {status}")
    return BlockVerdict("ok")


MANUAL_HINT = {
    "captcha": "open the URL in a browser, complete the check yourself, save the page or file and paste/upload it in the chat",
    "bot_challenge": "open the URL in a browser, save the page or file and paste/upload it in the chat",
    "waf_blocked": "the portal refused automated access; download it manually or use the official data feed",
    "geo_blocked": "fetch it through the in-country proxy configured for this source (DG_SOURCE_PROXIES) or manually",
    "rate_limited": "the portal is rate-limiting; retry later with fewer workers",
}
