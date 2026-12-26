import subprocess

import pytest

from scripts.check_hygiene import inspect_index


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        "nested/token.json",
        "credentials.json",
        "backup.PICKLE",
        "email_counter.json",
        "ledger.sqlite3-wal",
        "venv/hello.py",
        "client_secret_1.json",
    ],
)
def test_reject_tracked_files(tmp_path, name):
    subprocess.run(["git", "init", "-q"], check=True)
    file = tmp_path / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("not a real token")
    subprocess.run(["git", "add", "-f", "--", name], check=True)
    assert len(inspect_index(tmp_path)) == 1


def test_inspect_staged_not_working_tree(tmp_path):
    subprocess.run(["git", "init", "-q"], check=True)
    fake = "GOC" + "SPX-" + "a" * 25
    file = tmp_path / "safe.txt"
    file.write_text(fake)
    subprocess.run(["git", "add", "safe.txt"], check=True)
    file.write_text("harmless")
    result = inspect_index(tmp_path)
    assert len(result) == 1 and fake not in str(result)


def test_template_allowed(tmp_path):
    subprocess.run(["git", "init", "-q"], check=True)
    (tmp_path / ".env.example").write_text("OPENROUTER_API_KEY=\nOPENROUTER_MODEL=\n")
    subprocess.run(["git", "add", "-f", ".env.example"], check=True)
    assert not inspect_index(tmp_path)
