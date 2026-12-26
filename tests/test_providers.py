import base64
from email.message import EmailMessage

import pytest
import requests

import providers as p


def sample(*, sender="alice@example.org", reply="", automated=False, plain=True):
    msg = EmailMessage()
    msg["From"] = sender
    msg["Subject"] = "Subject"
    if automated:
        msg["Auto-Submitted"] = "auto-replied"
    if reply:
        msg["Reply-To"] = reply
    msg.set_content("Plain mail", subtype="plain" if plain else "html")
    msg.add_attachment(
        b"blob", maintype="application", subtype="octet-stream", filename="sample.file"
    )
    return {
        "id": "a1",
        "threadId": "b1",
        "labelIds": ["INBOX", "UNREAD"],
        "raw": base64.urlsafe_b64encode(msg.as_bytes()).decode(),
    }


def test_parse_plain_omit_attachment():
    item = p.parse_message(sample())
    assert item.text == "Plain mail"
    assert item.address == "alice@example.org"
    assert p.clean("a\x1b\x00b\u202e") == "a  b"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sender": "alice@example.org, bob@example.org"},
        {"reply": "bob@example.org"},
        {"automated": True},
        {"plain": False},
    ],
)
def test_refuse_unsafe_message(kwargs):
    with pytest.raises(p.BadMessage):
        p.parse_message(sample(**kwargs))


@pytest.mark.parametrize(
    "field,value", [("raw", "!!!"), ("labelIds", []), ("threadId", "../invalid")]
)
def test_malformed_or_read(field, value):
    msg = sample()
    msg[field] = value
    with pytest.raises(p.BadMessage):
        p.parse_message(msg)


def test_no_redirect_or_retry(monkeypatch):
    calls = []

    def redirect(self, method, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        assert kwargs["timeout"] == (5, 30)
        assert not self.trust_env
        calls.append((method, url))
        response = requests.Response()
        response.status_code = 307
        return response

    monkeypatch.setattr(requests.Session, "request", redirect)
    with pytest.raises(p.GmailError):
        p.Gmail("dummy").send({"raw": "dummy"})
    assert calls == [("POST", p.GMAIL + "/messages/send")]


def test_fake_gmail_roundtrip(monkeypatch):
    responses = iter(
        [
            {"emailAddress": "demo@example.org"},
            {"messages": [{"id": "a1"}]},
            sample(),
            {"id": "s1"},
            {"id": "a1"},
        ]
    )
    seen = []

    def mocked(url, token, payload, params):
        seen.append((url, payload, params))
        return next(responses)

    monkeypatch.setattr(p, "_call", mocked)
    mail = p.Gmail("dummy")
    assert mail.account() == "demo@example.org"
    assert mail.unread() == ["a1"]
    item = mail.fetch("a1")
    mail.send(p.prepare_reply(item, "test"))
    mail.mark_read("a1")
    assert seen[1][2]["labelIds"] == ["INBOX", "UNREAD"]
    assert seen[3][0].endswith("/messages/send")
    assert seen[4][1] == {"removeLabelIds": ["UNREAD"]}


def test_missing_config():
    with pytest.raises(p.GenerationError):
        p.generate("private")


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]},
        {"choices": [{"message": {"content": "  "}, "finish_reason": "stop"}]},
    ],
)
def test_no_fallback_text(monkeypatch, data):
    monkeypatch.setenv("OPENROUTER_API_KEY", "dummy")
    monkeypatch.setenv("OPENROUTER_MODEL", "fake")
    monkeypatch.setattr(p, "_call", lambda *args: data)
    with pytest.raises(p.GenerationError):
        p.generate("private")


def test_ai_success(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "dummy")
    monkeypatch.setenv("OPENROUTER_MODEL", "fake")

    def mock(url, token, payload):
        assert url == p.OPENROUTER
        assert payload["messages"][-1]["content"] == "body only"
        return {"choices": [{"finish_reason": "stop", "message": {"content": "approved preview"}}]}

    monkeypatch.setattr(p, "_call", mock)
    assert p.generate("body only") == "approved preview"
