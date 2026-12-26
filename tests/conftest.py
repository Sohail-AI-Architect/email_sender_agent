import pytest
import requests

import Gmail_auth as auth


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected external action")

    monkeypatch.chdir(tmp_path)
    for key in ("GMAIL_CLIENT_FILE", "OPENROUTER_API_KEY", "OPENROUTER_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(auth, "_vault", blocked)
    monkeypatch.setattr(auth, "_authorize", blocked)
    monkeypatch.setattr(requests.Session, "request", blocked)
