"""OAuth for one interactive Gmail user. Never load legacy token files."""

import json
import os
import sys
from pathlib import Path
from typing import Any, Protocol

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

ROOT = Path(__file__).resolve().parent
READ = "https://www.googleapis.com/auth/gmail.readonly"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"
TOKEN_URI = "https://oauth2.googleapis.com/token"
SERVICE = "Sohail-AI-Architect/email_sender_agent"


class AuthError(Exception):
    """A public error with no token, URL, local path or provider detail."""


class Vault(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


def _vault() -> Vault:
    # Instantiate an explicit backend. Never select a plaintext fallback plugin.
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        return WinVaultKeyring()
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring as MacVault

        return MacVault()
    if sys.platform.startswith("linux"):
        from keyring.backends.SecretService import Keyring as LinuxVault

        return LinuxVault()
    raise AuthError("An OS credential store is required.")


def _client() -> dict[str, str]:
    path = Path(os.environ["GMAIL_CLIENT_FILE"]).expanduser()
    if not path.is_absolute():
        raise AuthError("GMAIL_CLIENT_FILE must be absolute.")
    path = path.resolve(strict=True)
    if path.is_relative_to(ROOT) or not path.is_file() or path.suffix.lower() != ".json":
        raise AuthError("Use a Desktop client JSON file outside the repository.")
    if os.name == "posix" and (path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid()):
        raise AuthError("The client JSON must be private to its owner (chmod 600).")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict) or not isinstance(cfg.get("installed"), dict):
        raise AuthError("Create a Google Desktop client. Web client files are unsupported.")
    installed = cfg["installed"]
    cid = installed.get("client_id")
    secret = installed.get("client_secret")
    if not (
        isinstance(cid, str)
        and cid.endswith(".apps.googleusercontent.com")
        and isinstance(secret, str)
        and secret.strip()
    ):
        raise AuthError("Invalid Desktop client configuration.")
    # Do not follow custom endpoints from the config or from stored credentials.
    return {
        "client_id": cid,
        "client_secret": secret,
        "token_uri": TOKEN_URI,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
    }


def _authorize(client: dict[str, str], scope: str) -> Any:
    flow = InstalledAppFlow.from_client_config(
        {"installed": client}, scopes=[scope], autogenerate_code_verifier=True
    )
    return flow.run_local_server(
        host="127.0.0.1",
        port=0,
        timeout_seconds=180,
        prompt="consent",
        access_type="offline",
        authorization_prompt_message=None,
    )


def _slot(client: dict[str, str], scope: str) -> str:
    return client["client_id"] + "/" + scope.rsplit(".", 1)[-1]


def forget_tokens() -> None:
    """Remove this client's two local grants. Provider revocation is separate."""
    try:
        client = _client()
        store = _vault()
        for scope in (READ, MODIFY):
            key = _slot(client, scope)
            if store.get_password(SERVICE, key) is not None:
                store.delete_password(SERVICE, key)
    except AuthError:
        raise
    except Exception:  # noqa: BLE001 - redact all third-party errors at this boundary
        raise AuthError("Could not clear the local OAuth store.") from None


def get_access_token(*, sending: bool = False) -> str:
    """Acquire one short-lived bearer token. Only the refresh token persists."""
    scope = MODIFY if sending else READ
    try:
        client = _client()
        store = _vault()
        slot = _slot(client, scope)
        cached = store.get_password(SERVICE, slot)
        creds: Any
        if cached is None:
            creds = _authorize(client, scope)
        else:
            if not cached.strip():
                raise AuthError("Invalid stored grant. Clear the local grant and authorize again.")
            creds = Credentials(
                token=None,
                refresh_token=cached,
                token_uri=TOKEN_URI,
                client_id=client["client_id"],
                client_secret=client["client_secret"],
                scopes=[scope],
            )
            creds.refresh(Request())
        if creds.granted_scopes is not None and set(creds.granted_scopes) != {scope}:
            raise AuthError("Unexpected Gmail permissions. Review the Google grant.")
        token, refresh = creds.token, creds.refresh_token
        if not (isinstance(token, str) and token and isinstance(refresh, str) and refresh):
            raise AuthError("Incomplete Google grant. Reauthorize the Desktop client.")
        if cached != refresh:
            store.set_password(SERVICE, slot, refresh)
            if store.get_password(SERVICE, slot) != refresh:
                raise AuthError("Secure storage verification failed.")
        return token
    except AuthError:
        raise
    except Exception:  # noqa: BLE001 - redact all third-party errors at this boundary
        # Third-party exceptions may embed response bodies or callback URLs.
        raise AuthError(
            "Gmail authorization failed. Check the Desktop client and OS vault."
        ) from None
