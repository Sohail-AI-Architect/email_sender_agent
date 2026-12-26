import base64
import logging
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser

import pytest
import requests

import main
from mail_state import Duplicate, Ledger
from providers import BadMessage, GenerationError, GmailError, Incoming, UncertainDelivery

ITEM = Incoming(
    "original-id",
    "sender@example.org",
    "private subject",
    "private text",
    "thread1",
    "<id@example.org>",
)
OWNER = "owner@example.org"
CONFIRM = "SEND sender@example.org"


class Mail:
    def __init__(self):
        self.sent = []
        self.read = []
        self.item = ITEM

    def account(self):
        return OWNER

    def unread(self):
        return [self.item.message_id]

    def fetch(self, mid):
        assert mid == self.item.message_id
        return self.item

    def send(self, payload):
        self.sent.append(payload)

    def mark_read(self, mid):
        self.read.append(mid)


def run(mail, path, answers, *, ai=False, send=False, gen=None):
    seen = []
    it = iter(answers)
    main.review(
        mail,
        ai=ai,
        sending=send,
        ask=lambda _: next(it),
        show=seen.append,
        draft_fn=gen or (lambda _: pytest.fail("No AI request expected")),
        db_path=lambda: path,
    )
    return seen


def test_default_local_preview(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "get_access_token", lambda **kw: pytest.fail("Unexpected auth"))
    assert main.main([]) == 0
    assert "Offline preview" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_local_file(tmp_path, capsys):
    file = tmp_path / "draft.txt"
    file.write_text("my local reply")
    assert main.main(["--preview-file", str(file)]) == 0
    assert "my local reply" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--ai", "--send", "--sen"])
def test_unsafe_modes_rejected(flag):
    with pytest.raises(SystemExit):
        main.main([flag])


def test_piped_confirmation_refused(monkeypatch):
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: False)
    assert main.main(["--gmail", "--send"]) == 2


@pytest.mark.parametrize(
    "args",
    [
        [""],
        ["0"],
        ["1", ""],
        ["1", "hello", ""],
        ["1", "hello", "SEND"],
        ["1", "hello", "SEND other@example.org"],
    ],
)
def test_no_send_without_exact_approval(tmp_path, args):
    mail = Mail()
    run(mail, tmp_path / "db", args, send=True)
    assert not mail.sent and not mail.read
    assert not (tmp_path / "db").exists()


def test_preview_only(tmp_path):
    mail = Mail()
    view = run(mail, tmp_path / "db", ["1", "test draft"])
    assert "test draft" in "\n".join(view)
    assert not mail.sent and not mail.read
    assert not (tmp_path / "db").exists()


def test_privacy_requires_approval(tmp_path):
    mail = Mail()
    run(mail, tmp_path / "db", ["1", "no"], ai=True, send=True)
    assert not mail.sent and not mail.read


def test_shared_body_only(tmp_path):
    mail = Mail()
    calls = []

    def ai(body):
        calls.append(body)
        return "offline draft"

    run(mail, tmp_path / "db", ["1", "SHARE", "no"], ai=True, send=True, gen=ai)
    assert calls == [ITEM.text]
    assert not mail.sent and not mail.read


def test_generation_failure_does_not_send(tmp_path):
    def fail(body):
        raise GenerationError("unavailable")

    mail = Mail()
    with pytest.raises(GenerationError):
        run(mail, tmp_path / "db", ["1", "SHARE"], ai=True, send=True, gen=fail)
    assert not mail.sent and not mail.read
    assert not (tmp_path / "db").exists()


def test_send_once_and_sanitized_logs(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    path = tmp_path / "db"
    mail = Mail()
    answers = ["1", "draft secret", CONFIRM]
    run(mail, path, answers, send=True)
    with pytest.raises(Duplicate):
        run(mail, path, answers, send=True)
    assert len(mail.sent) == 1 and mail.read == [ITEM.message_id]
    payload = mail.sent[0]
    assert payload["threadId"] == ITEM.thread_id
    parsed = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(payload["raw"]))
    assert parsed["To"] == ITEM.address and parsed["In-Reply-To"] == ITEM.reference
    assert parsed.get_content().strip() == "draft secret"
    assert "delivery_confirmed" in caplog.text
    for value in [OWNER, ITEM.subject, ITEM.text, ITEM.address, ITEM.message_id, "draft secret"]:
        assert value not in caplog.text
        assert value.encode() not in path.read_bytes()


def test_failure_no_automatic_retry(tmp_path, caplog):
    mail = Mail()

    def timeout(payload):
        raise requests.Timeout("sensitive")

    mail.send = timeout
    ledger = Ledger(tmp_path / "db", OWNER)
    with pytest.raises(UncertainDelivery):
        main.deliver(mail, ledger, ITEM, "draft")
    with pytest.raises(Duplicate):
        main.deliver(mail, ledger, ITEM, "draft")
    assert not mail.read and "sensitive" not in caplog.text
    assert ledger.counts(datetime.now(UTC).date().isoformat()) == (0, 1)


def test_read_failure_keeps_confirmed(tmp_path):
    mail = Mail()

    def error(mid):
        raise GmailError("label failure")

    mail.mark_read = error
    ledger = Ledger(tmp_path / "db", OWNER)
    with pytest.raises(GmailError, match="successfully"):
        main.deliver(mail, ledger, ITEM, "draft")
    assert ledger.counts(datetime.now(UTC).date().isoformat()) == (1, 0)
    with pytest.raises(Duplicate):
        main.deliver(mail, ledger, ITEM, "draft")
    assert len(mail.sent) == 1


def test_message_changed(tmp_path):
    mail = Mail()
    sequence = iter([ITEM, Incoming("a", "b@example.org", "x", "y")])
    mail.fetch = lambda _: next(sequence)
    with pytest.raises(BadMessage):
        run(mail, tmp_path / "db", ["1", "draft", CONFIRM], send=True)
    assert not mail.sent
