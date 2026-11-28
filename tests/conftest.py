"""Shared test setup.

agent.detective loads .env on import, so a real key there would make mocked tests
call the real API. Every test runs without the Groq key unless it opts in by
setting it itself; the opt-in live tests (test_live_*) keep the real environment.
"""
import pytest


@pytest.fixture(autouse=True)
def no_real_groq_key(request, monkeypatch):
    if not request.node.name.startswith("test_live_"):
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
