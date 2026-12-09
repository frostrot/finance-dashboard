"""core/secrets: one interface over the macOS Keychain and an env / 0600 .env fallback. Synthetic values only."""
import os
import stat
from types import SimpleNamespace

import pytest

from finboard.core import secrets


@pytest.fixture
def filestore(monkeypatch, tmp_path):
    path = tmp_path / ".env"
    monkeypatch.setenv("FINBOARD_SECRETS", "file")
    monkeypatch.setenv("FINBOARD_SECRETS_FILE", str(path))
    for k in [k for k in os.environ if k.startswith("FINBOARD_GMAIL__") or k.startswith("FINBOARD_CAS__")]:
        monkeypatch.delenv(k)
    return path


def test_backend_choice(monkeypatch):
    monkeypatch.delenv("FINBOARD_SECRETS", raising=False)
    monkeypatch.setattr(secrets.sys, "platform", "linux")
    assert secrets.backend() == "file"
    monkeypatch.setattr(secrets.sys, "platform", "darwin")
    assert secrets.backend() == "keychain"
    monkeypatch.setenv("FINBOARD_SECRETS", "file")
    assert secrets.backend() == "file"


def test_env_names():
    assert secrets.env_name(secrets.GMAIL, "jane.doe@example.com") == "FINBOARD_GMAIL__JANE_DOE_EXAMPLE_COM"
    assert secrets.env_name(secrets.CAS, "id:hdfc_customer") == "FINBOARD_CAS__ID_HDFC_CUSTOMER"


def test_file_store_roundtrip_is_private(filestore):
    assert secrets.get(secrets.CAS, "pan") is None and not secrets.has(secrets.CAS, "pan")
    secrets.store(secrets.CAS, "pan", "PAN-SAMPLE-1")
    secrets.store(secrets.CAS, "id:axis_crn", 'we"ird\\value #x')
    secrets.store(secrets.CAS, "pan", "PAN-SAMPLE-2")                         # replaces, no duplicate line
    assert stat.S_IMODE(filestore.stat().st_mode) == 0o600
    assert filestore.read_text().count("FINBOARD_CAS__PAN=") == 1
    assert secrets.get(secrets.CAS, "pan") == "PAN-SAMPLE-2"
    assert secrets.get(secrets.CAS, "id:axis_crn") == 'we"ird\\value #x'
    assert secrets.accounts(secrets.CAS) == {"pan", "id:axis_crn"}
    assert not [p for p in filestore.parent.iterdir() if p.name.endswith(".tmp")]   # no temporary file left behind


def test_environment_wins_and_hand_written_lines_parse(filestore, monkeypatch):
    filestore.write_text("# comment\nexport FINBOARD_CAS__NAME='JANE DOE'\nFINBOARD_CAS__DOB = 01011990\n")
    filestore.chmod(0o600)
    assert secrets.get(secrets.CAS, "name") == "JANE DOE" and secrets.get(secrets.CAS, "dob") == "01011990"
    monkeypatch.setenv("FINBOARD_CAS__DOB", "02021990")
    monkeypatch.setenv("FINBOARD_CAS__ID_HDFC_CUSTOMER", "12345678")
    assert secrets.get(secrets.CAS, "dob") == "02021990"
    assert secrets.get(secrets.CAS, "id:hdfc_customer") == "12345678"
    assert "id:hdfc_customer" in secrets.accounts(secrets.CAS)


def test_open_file_is_ignored_and_not_written(filestore):
    filestore.write_text("FINBOARD_CAS__PAN=PAN-SAMPLE-1\n")
    filestore.chmod(0o644)
    assert "chmod 600" in secrets.file_problem()
    assert secrets.get(secrets.CAS, "pan") is None
    with pytest.raises(secrets.SecretsError) as e:
        secrets.store(secrets.CAS, "dob", "01011990")
    assert "01011990" not in str(e.value)


def test_rejects_line_breaks(filestore):
    with pytest.raises(secrets.SecretsError):
        secrets.store(secrets.GMAIL, "a@example.com", "line\nbreak")
    assert not filestore.exists()


def test_keychain_store_keeps_the_secret_out_of_argv(monkeypatch):
    """The secret goes to `security -i` on stdin, never into the process arguments."""
    monkeypatch.setenv("FINBOARD_SECRETS", "keychain")
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["input"] = argv, kw.get("input")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(secrets.subprocess, "run", fake_run)
    secrets.store(secrets.GMAIL, "jane.doe@example.com", 'pa"ss\\word')
    assert seen["argv"] == ["/usr/bin/security", "-i"]
    assert seen["input"].startswith("add-generic-password -U ") and '"pa\\"ss\\\\word"' in seen["input"]


def test_keychain_reads_fall_back_to_legacy_names(monkeypatch):
    monkeypatch.setenv("FINBOARD_SECRETS", "keychain")
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        svc = argv[argv.index("-s") + 1]
        return SimpleNamespace(returncode=0 if svc == "finance-dashboard-cas" else 44, stdout="PAN-SAMPLE-1\n")
    monkeypatch.setattr(secrets.subprocess, "run", fake_run)
    assert secrets.get(secrets.CAS, "pan") == "PAN-SAMPLE-1"
    calls.clear()
    assert secrets.has(secrets.CAS, "pan") and all("-w" not in c for c in calls)


def test_keychain_accounts_lists_names_only(monkeypatch):
    monkeypatch.setenv("FINBOARD_SECRETS", "keychain")
    dump = '''keychain: "/Users/x/login.keychain-db"
class: "genp"
attributes:
    "acct"<blob>="id:jane_cust"
    "svce"<blob>="finboard-cas"
keychain: "/Users/x/login.keychain-db"
class: "genp"
attributes:
    "acct"<blob>="jane.doe@example.com"
    "svce"<blob>="finboard-gmail"
'''
    monkeypatch.setattr(secrets.subprocess, "run", lambda argv, **kw: SimpleNamespace(returncode=0, stdout=dump))
    assert secrets.accounts(secrets.CAS) == {"id:jane_cust"}


def test_cli_set_list_where(filestore, monkeypatch, capsys):
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "PAN-SAMPLE-1")
    assert secrets.main(["set", "cas", "pan"]) == 0
    assert secrets.main(["list"]) == 0
    assert secrets.main(["where"]) == 0
    out = capsys.readouterr().out
    assert "finboard-cas\tpan" in out and "PAN-SAMPLE-1" not in out
    assert secrets.main(["bogus"]) == 2
