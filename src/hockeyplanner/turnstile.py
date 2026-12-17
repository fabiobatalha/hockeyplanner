"""Validate Cloudflare Turnstile tokens for public authentication forms."""

import json
from http.client import HTTPException
from os import getenv
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen


class Turnstile:
    def __init__(self, public_root: str):
        self.site_key = getenv("HOCKEYPLANNER_TURNSTILE_SITE_KEY", "").strip()
        self._secret = getenv("HOCKEYPLANNER_TURNSTILE_SECRET_KEY", "").strip()
        self.hostname = urlsplit(public_root).hostname
        if bool(self.site_key) != bool(self._secret):
            raise ValueError("Turnstile requires both the site key and the secret key.")

    def verify(self, token, action: str) -> bool:
        if not isinstance(token, str) or not 0 < len(token) <= 2048 or not token.isascii():
            return False
        body = urlencode({"secret": self._secret, "response": token}).encode()
        try:
            with urlopen(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify", body, timeout=5
            ) as response:
                result = json.load(response)
        except (OSError, HTTPException, ValueError) as error:
            raise ConnectionError("Turnstile unavailable") from error
        return (
            isinstance(result, dict)
            and result.get("success") is True
            and result.get("hostname") == self.hostname
            and result.get("action") == action
        )
