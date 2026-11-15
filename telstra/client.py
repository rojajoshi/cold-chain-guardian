"""Telstra sandbox client: auth, token handling, shared headers.

Base URL comes from TELSTRA_BASE_URL in .env. Tokens expire after 60 min.
For now we use a token generated on the sandbox page (TELSTRA_TOKEN).
"""
import os

from dotenv import load_dotenv

load_dotenv()

BASE_URL = os.getenv("TELSTRA_BASE_URL")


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
