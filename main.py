"""Preview locally by default. A single approved message is the unit of work."""

import argparse
import logging
import os
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from dotenv import load_dotenv

from Gmail_auth import AuthError, forget_tokens, get_access_token
from mail_state import DailyLimit, Duplicate, Ledger, StateError, state_file
from providers import (
    LIMIT,
    BadMessage,
    GenerationError,
    Gmail,
    GmailError,
    Incoming,
    MailError,
    UncertainDelivery,
    clean,
    generate,
    prepare_reply,
    reply_subject,
)

LOG = logging.getLogger("mail_agent")


class Mailbox(Protocol):
    def account(self) -> str: ...
    def unread(self) -> list[str]: ...
    def fetch(self, message_id: str) -> Incoming: ...
    def send(self, payload: dict[str, str]) -> None: ...
    def mark_read(self, message_id: str) -> None: ...


def deliver(mail: Mailbox, ledger: Ledger, item: Incoming, draft: str) -> None:
    payload = prepare_reply(item, draft)
    op = ledger.reserve(item.message_id)
    LOG.info("delivery_reserved op=%s", op)
    try:
        mail.send(payload)
        ledger.complete(op)
    except (MailError, OSError, sqlite3.Error, StateError):
        LOG.error("delivery_uncertain op=%s", op)
        raise UncertainDelivery("Check Gmail Sent before any further action.") from None
    LOG.info("delivery_confirmed op=%s", op)
    try:
        mail.mark_read(item.message_id)
    except (MailError, OSError):
        LOG.warning("read_label_failed op=%s", op)
        raise GmailError(
            "Sent successfully. Mark the original read manually. Do not resend."
        ) from None


def review(
    mail: Mailbox,
    *,
    ai: bool,
    sending: bool,
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
    draft_fn: Callable[[str], str] = generate,
    db_path: Callable[[], Path] = state_file,
) -> None:
    account = mail.account()
    ids = mail.unread()
    if not ids:
        show("No unread inbox messages.")
        return
    show(f"Signed in as {account}. Select one unread message in Gmail list order.")
    number = ask(f"Choose 1 through {len(ids)} or press Enter to cancel: ")
    if number not in {str(n) for n in range(1, len(ids) + 1)}:
        show("Cancelled.")
        return
    item = mail.fetch(ids[int(number) - 1])
    if item.address.casefold() == account.casefold():
        raise BadMessage("Self-replies are disabled.")
    # Content is shown only in an interactive terminal. Never pass it to logging.
    show(
        f"From {item.address}\nSubject {item.subject}\n--- Untrusted email ---\n{item.text}\n--- End email ---"
    )
    if ai:
        show(
            "OpenRouter and the selected model provider will receive the plain text above, including quoted material and signatures."
        )
        if ask("Type SHARE to approve this one request: ") != "SHARE":
            show("Cancelled before generation.")
            return
        draft = draft_fn(item.text)
    else:
        draft = clean(ask("Write a one-line reply for preview, or press Enter to stop: "))
    if not draft:
        show("No draft. Nothing sent.")
        return
    if len(draft) > LIMIT:
        raise BadMessage("Draft too long.")
    show(
        f"--- Reply preview ---\nFrom {account}\nTo {item.address}\nSubject {reply_subject(item)}\n\n{draft}\n--- End preview ---"
    )
    if not sending:
        show("Preview only. Nothing sent or marked read.")
        return
    if ask(f"Type SEND {item.address} to send this exact reply: ") != "SEND " + item.address:
        show("Cancelled. Nothing sent.")
        return
    # Confirm the source is still unread and unchanged after human review.
    if mail.fetch(item.message_id) != item:
        raise BadMessage("Message changed. Start a new review.")
    deliver(mail, Ledger(db_path(), account), item, draft)
    show("Gmail confirmed the send. Original marked read.")


def local_preview(path: Path | None) -> None:
    if path is None:
        text = "Thank you for your message. I will review it and follow up."
    else:
        with path.open("r", encoding="utf-8") as handle:
            text = clean(handle.read(LIMIT + 1))
        if not text or len(text) > LIMIT:
            raise BadMessage("Use a nonempty UTF-8 draft up to 8000 characters.")
    print("Offline preview only. No Gmail, OpenRouter or delivery operations.")
    print(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview-file", type=Path, help="local UTF-8 draft to display")
    modes.add_argument("--gmail", action="store_true", help="interactive one-message review")
    modes.add_argument("--forget-tokens", action="store_true", help="clear local OAuth grants")
    parser.add_argument("--ai", action="store_true", help="offer a separately approved AI draft")
    parser.add_argument("--send", action="store_true", help="allow one final confirmation prompt")
    args = parser.parse_args(argv)
    if (args.send or args.ai) and not args.gmail:
        parser.error("--ai and --send require --gmail")
    try:
        if not args.gmail and not args.forget_tokens:
            local_preview(args.preview_file)
            return 0
        if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
            print("Use a private, interactive terminal.", file=sys.stderr)
            return 2
        load_dotenv(
            Path(__file__).resolve().with_name(".env"),
            override=False,
            interpolate=False,
        )
        if args.forget_tokens:
            if input("Type FORGET to remove the local grants: ") == "FORGET":
                forget_tokens()
                print("Local grants removed. Revoke Google access separately if needed.")
            return 0
        if args.ai and not all(
            os.getenv(name, "").strip() for name in ("OPENROUTER_MODEL", "OPENROUTER_API_KEY")
        ):
            raise GenerationError("Configure OpenRouter first.")
        token = get_access_token(sending=args.send)
        review(Gmail(token), ai=args.ai, sending=args.send)
        return 0
    except (KeyboardInterrupt, EOFError):
        print("Stopped. Check Gmail Sent if delivery had begun.", file=sys.stderr)
        return 130
    except UncertainDelivery:
        print(
            "Send outcome unknown. The reservation remains blocked. Check Gmail Sent.",
            file=sys.stderr,
        )
        return 3
    except (
        AuthError,
        BadMessage,
        DailyLimit,
        Duplicate,
        GenerationError,
        GmailError,
    ) as error:
        # Public messages are constant strings defined by our adapters.
        print(str(error), file=sys.stderr)
        return 2
    except (OSError, UnicodeError, sqlite3.Error, StateError):
        print(
            "Local file or storage error. Check delivery status before retrying.",
            file=sys.stderr,
        )
        return 2
    except Exception:  # noqa: BLE001 - suppress private data from unexpected SDK exceptions
        print("Unexpected failure. Check Gmail Sent. No automatic retry.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for name in (
        "google_auth_oauthlib",
        "oauthlib",
        "requests_oauthlib",
        "urllib3",
        "google.auth",
    ):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
    raise SystemExit(main())
