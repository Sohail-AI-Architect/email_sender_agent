import json
import os
from types import SimpleNamespace

import pytest

import Gmail_auth as auth


class Store:
    def __init__(self):
        self.data = {}

    def get_password(self, service, user):
        return self.data.get((service, user))

    def set_password(self, service, user, value):
        self.data[service, user] = value

    def delete_password(self, service, user):
        del self.data[service, user]


@pytest.fixture
def client(monkeypatch, tmp_path):
    file = tmp_path / "desktop.json"
    file.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "example.apps.googleusercontent.com",
                    "client_secret": "dummy",
                }
            }
        )
    )
    file.chmod(0o600)
    monkeypatch.setattr(auth, "ROOT", tmp_path / "checkout")
    monkeypatch.setenv("GMAIL_CLIENT_FILE", str(file))
    return file


def grant(scope):
    return SimpleNamespace(token="transient", refresh_token="vault-only", granted_scopes=[scope])


def test_missing_config():
    with pytest.raises(auth.AuthError):
        auth.get_access_token()


@pytest.mark.parametrize("contents", ["invalid", "{}", '{"web": {}}'])
def test_invalid_client(client, contents):
    client.write_text(contents)
    with pytest.raises(auth.AuthError):
        auth.get_access_token()


def test_inside_repo(client, monkeypatch):
    monkeypatch.setattr(auth, "ROOT", client.parent)
    with pytest.raises(auth.AuthError, match="outside"):
        auth.get_access_token()


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode check")
def test_permissions(client):
    client.chmod(0o644)
    with pytest.raises(auth.AuthError, match="private"):
        auth.get_access_token()


def test_no_pickle_or_plaintext(client, monkeypatch, tmp_path):
    legacy = tmp_path / "token.pickle"
    legacy.write_text("do not load")
    store = Store()
    monkeypatch.setattr(auth, "_vault", lambda: store)
    monkeypatch.setattr(auth, "_authorize", lambda c, s: grant(s))
    assert auth.get_access_token() == "transient"
    assert auth.get_access_token(sending=True) == "transient"
    assert len(store.data) == 2
    assert set(store.data.values()) == {"vault-only"}
    assert legacy.read_text() == "do not load"
    assert not (tmp_path / "token.json").exists()
    auth.forget_tokens()
    assert not store.data


def test_refresh(client, monkeypatch):
    store = Store()
    monkeypatch.setattr(auth, "_vault", lambda: store)
    slot = auth._slot(auth._client(), auth.READ)
    store.set_password(auth.SERVICE, slot, "old")

    def fake(**kwargs):
        assert kwargs["refresh_token"] == "old"
        assert kwargs["token_uri"] == auth.TOKEN_URI
        creds = grant(auth.READ)
        creds.refresh = lambda req: None
        return creds

    monkeypatch.setattr(auth, "Credentials", fake)
    assert auth.get_access_token() == "transient"
    assert store.get_password(auth.SERVICE, slot) == "vault-only"


def test_wrong_scope(client, monkeypatch):
    store = Store()
    monkeypatch.setattr(auth, "_vault", lambda: store)
    monkeypatch.setattr(auth, "_authorize", lambda c, s: grant(auth.MODIFY))
    with pytest.raises(auth.AuthError):
        auth.get_access_token()
    assert not store.data


def test_vault_fails_closed(client, monkeypatch):
    def broken():
        raise RuntimeError("private data")

    monkeypatch.setattr(auth, "_vault", broken)
    with pytest.raises(auth.AuthError) as err:
        auth.get_access_token()
    assert "private data" not in str(err.value)
