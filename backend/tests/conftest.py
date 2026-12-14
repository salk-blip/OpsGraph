"""Keep developer credentials out of offline tests, including .env defaults."""
import pytest


@pytest.fixture(autouse=True)
def offline_credentials(monkeypatch):
    for name in ("LLM_API_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.setenv(name, "")
