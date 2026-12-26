"""Check staged filenames and staged blobs. Never report matched values."""

import os
import re
import subprocess
import sys
from pathlib import Path

DENY = re.compile(
    r"(?:^|/)(?:"
    r"\.env(?:\..*)?|credentials\.json|token\.json|email_counter\.json|"
    r"(?:client_secret|service-account).*\.json|"
    r".*\.(?:pickle|pkl|eml|pem|p12|pfx|pyc|log|(?:sqlite3?|db)(?:-.+)?)|"
    r"(?:venv|\.venv|__pycache__|node_modules)/.*)$",
    re.IGNORECASE,
)
SENSITIVE = re.compile(
    rb"(?:AIza[A-Za-z0-9_-]{35}|GOCSPX-[A-Za-z0-9_-]{20,}|"
    rb"sk-or-v1-[0-9a-fA-F]{32,}|ya29\.[a-zA-Z0-9_.-]{20,}|"
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
    rb'(?i:"(?:client_secret|refresh_token|access_token)"\s*:\s*"[^"]{12,}")|'
    rb"(?im:^\s*(?:OPENROUTER_API_KEY|GEMINI_API_KEY)[ \t]*=[ \t]*(?!os\.getenv\()\S{8,}))"
)


def inspect_index(root: Path) -> list[str]:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=root)

    problems = []
    for record in git("ls-files", "--stage", "-z").split(b"\0"):
        if not record:
            continue
        meta, name = record.split(b"\t", 1)
        mode, oid, stage = meta.decode("ascii").split()
        path = os.fsdecode(name)
        if stage != "0" or mode not in ("100644", "100755"):
            problems.append(f"Unmerged or nonregular path {path!a}")
        elif DENY.search(path) and path != ".env.example":
            problems.append(f"Forbidden tracked path {path!a}")
        elif int(git("cat-file", "-s", oid)) > 2_000_000:
            problems.append(f"Oversized blob needs review {path!a}")
        elif SENSITIVE.search(git("cat-file", "blob", oid)):
            problems.append(f"Possible credential in {path!a}")
    return problems


def main() -> int:
    findings = inspect_index(Path(__file__).resolve().parents[1])
    for finding in findings:
        print(finding, file=sys.stderr)
    if not findings:
        print("Tracked-file hygiene passed.")
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
