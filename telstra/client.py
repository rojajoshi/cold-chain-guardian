"""Telstra sandbox client: auth, token handling, shared headers.

Base URL comes from TELSTRA_BASE_URL in .env. Tokens expire after 60 min.
For now we use a token generated on the sandbox page (TELSTRA_TOKEN).
"""
import os
import uuid
from urllib.parse import quote, urlencode

import requests
from dotenv import load_dotenv

load_dotenv()

BASE_URL = os.getenv(
    "TELSTRA_BASE_URL",
    "https://prod.okapi.ogw.evolve.okapi.telstra.com/telstradev/v1/sandbox",
).rstrip("/")
TIMEOUT_S = 15


class TelstraError(Exception):
    """A Telstra API call returned an error status."""

    def __init__(self, status: int, body):
        self.status = status
        self.body = body
        super().__init__(f"Telstra API error {status}: {body}")


def get_token() -> str:
    """Return a bearer token from TELSTRA_TOKEN in .env."""
    token = (os.getenv("TELSTRA_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "TELSTRA_TOKEN is empty. Generate a token on the sandbox page and paste it into .env"
        )
    return token


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {get_token()}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Charset": "utf-8",
        "Content-Language": "en-au",
        "Correlation-Id": str(uuid.uuid4()),
    }


def call(method: str, path: str, params: dict | None = None, body: dict | None = None):
    """Call a sandbox endpoint and return the parsed JSON body.

    Raises TelstraError for non-2xx responses (the body is kept so callers can
    read error codes such as LOCATION_VERIFICATION.UNABLE_TO_LOCATE).
    """
    url = f"{BASE_URL}/{path.lstrip('/')}"
    if params:
        # The API rejects '+' for spaces ("Geelong West"), so encode as %20.
        url += "?" + urlencode(params, quote_via=quote)
    resp = requests.request(method, url, headers=_headers(), json=body, timeout=TIMEOUT_S)
    try:
        data = resp.json()
    except ValueError:
        data = resp.text
    if resp.status_code == 401:
        raise TelstraError(401, "Token rejected or expired. Generate a new one on the sandbox page.")
    if not resp.ok:
        raise TelstraError(resp.status_code, data)
    return data
