"""Telstra sandbox client: auth, token handling, shared headers.

Base URL comes from TELSTRA_BASE_URL in .env. Tokens expire after 60 min.
"""
import os

from dotenv import load_dotenv

load_dotenv()

BASE_URL = os.getenv("TELSTRA_BASE_URL")


def get_token() -> str:
    """Return a bearer token. TODO: client credentials flow; fall back to TELSTRA_TOKEN."""
    token = os.getenv("TELSTRA_TOKEN")
    if token:
        return token
    raise NotImplementedError("Add client credentials flow")
