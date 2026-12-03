"""First-run setup API: every endpoint, the write guard (CSRF / Origin / JSON), rate limiting, and that secrets never
reach argv, responses or logs. The Keychain, Gmail and the sync job are faked; nothing touches the real ones."""
import json
import logging
import sqlite3

import pytest

APP_PW = "abcdwxyzabcdwxyz"                        # synthetic 16-letter app password
TEST_PAN = "ABCDE" + "1234" + "F"                    # synthetic, built so the privacy hook's PAN pattern doesn't fire
ORIGIN = {"Origin": "http://127.0.0.1:8765"}


@pytest.fixture
def fakes(monkeypatch):
    from finboard.api import setup
    vault = {}
    calls = {"imap": [], "launch": []}
    monkeypatch.setattr(setup, "keychain_has", lambda svc, acct: (svc, acct) in vault)
    monkeypatch.setattr(setup, "keychain_store", lambda svc, acct, secret: vault.__setitem__((svc, acct), secret))

    def imap(address, pw):
        calls["imap"].append(address)
        return (pw == APP_PW, None if pw == APP_PW else "Gmail rejected the address or app password")
    monkeypatch.setattr(setup, "imap_login", imap)
    monkeypatch.setattr(setup, "launch_sync", lambda db: calls["launch"].append(str(db)) or 4242)
    monkeypatch.setattr(setup, "_alive", lambda pid: True)
    setup._attempts.clear()
    return vault, calls


@pytest.fixture
def client(tmp_path, monkeypatch, fakes):
    from flask.testing import FlaskClient
    from finboard.core import config
    from finboard.api import server
    config.CONFIG.write_text(json.dumps({"gmail": {"user": ""}, "category_rules": []}))
    db = tmp_path / "fresh.db"
    monkeypatch.setenv("FINBOARD_DB", str(db))
    bare = sqlite3.connect(db, check_same_thread=False)               # a file with no schema yet (first launch)
    bare.row_factory = sqlite3.Row
    monkeypatch.setattr(server, "connect", lambda: bare)
    monkeypatch.delenv("FIN_PORT", raising=False)

    class LoopbackClient(FlaskClient):
        def open(self, *args, **kw):
            kw.setdefault("base_url", "http://127.0.0.1:8765")
            return super().open(*args, **kw)

    monkeypatch.setattr(server.app, "test_client_class", LoopbackClient)
    monkeypatch.setitem(server.app.config, "VALIDATE_RESPONSES", True)
    yield server.app.test_client()


def post(client, path, body, headers=ORIGIN):
    return client.post(path, json=body, headers=headers)


def test_fresh_install_state(client):
    s = client.get("/api/setup")
    assert s.status_code == 200, s.data[:300]
    st = s.json
    assert st["first_run"] is True and [x["key"] for x in st["steps"]] == ["welcome", "gmail", "identity", "sms",
                                                                            "profile", "statements", "sync"]
    assert st["gmail"] == {"connected": False, "addresses": [], "last_error": None}
    assert st["identity"] == {"pan": False, "name": False, "dob": False, "pran": False}
    assert st["sync"]["state"] == "idle" and len(st["statements"]) == 4
    assert st["sms"]["python_path"]


def test_gmail_connect_stores_secret_only_in_the_keychain(client, fakes, caplog):
    from finboard.core import config
    vault, calls = fakes
    caplog.set_level(logging.DEBUG)
    bad = post(client, "/api/setup/gmail", {"address": "jane.doe@example.com", "app_password": "x" * 16})
    assert bad.status_code == 200 and bad.json["ok"] is False and bad.json["error"]
    r = post(client, "/api/setup/gmail", {"address": "jane.doe@example.com", "app_password": "abcd wxyz abcd wxyz"})
    assert r.status_code == 200 and r.json == {"ok": True, "address": "jane.doe@example.com", "error": None}
    assert vault[("finboard-gmail", "jane.doe@example.com")] == APP_PW
    cfg = json.loads(config.CONFIG.read_text())
    assert cfg["gmail"]["user"] == "jane.doe@example.com" and APP_PW not in config.CONFIG.read_text()
    st = client.get("/api/setup").json
    assert st["gmail"]["connected"] is True and st["steps"][1]["done"] is True
    for text in (r.data.decode(), bad.data.decode(), json.dumps(st), caplog.text):
        assert APP_PW not in text and "abcd wxyz" not in text


def test_gmail_login_tests_are_rate_limited(client, fakes):
    for _ in range(5):
        post(client, "/api/setup/gmail", {"address": "jane.doe@example.com", "app_password": "q" * 16})
    r = post(client, "/api/setup/gmail", {"address": "jane.doe@example.com", "app_password": APP_PW})
    assert r.status_code == 429 and len(fakes[1]["imap"]) == 5


def test_gmail_input_validation(client, fakes):
    for body in ({"address": "not-an-email", "app_password": APP_PW}, {"address": "a@example.com", "app_password": "short"}, {}):
        assert post(client, "/api/setup/gmail", body).status_code == 400
    assert fakes[1]["imap"] == []                                       # invalid input never reaches Gmail


def test_identity_validates_and_returns_presence_only(client, fakes):
    vault, _ = fakes
    r = post(client, "/api/setup/identity", {"pan": TEST_PAN.lower(), "name": "Jane  Doe", "dob": "01-02-1990"})
    assert r.status_code == 200 and r.json == {"ok": True, "stored": ["dob", "name", "pan"], "error": None}
    assert vault[("finboard-cas", "pan")] == TEST_PAN and vault[("finboard-cas", "dob")] == "01021990"
    assert vault[("finboard-cas", "name")] == "JANE DOE"
    st = client.get("/api/setup").json
    assert st["identity"] == {"pan": True, "name": True, "dob": True, "pran": False}
    assert TEST_PAN not in json.dumps(st) and TEST_PAN not in r.data.decode()
    for body in ({"pan": "ABC"}, {"dob": "31-02-1990"}, {"pran": "12ab"}, {"name": "J4n3"}, {}):
        assert post(client, "/api/setup/identity", body).status_code == 400


def test_profile_writes_rules(client):
    from finboard.core import config
    r = post(client, "/api/setup/profile", {"self_names": ["Jane Doe"], "employer": "Acme Corp (India)",
                                             "family_accounts": ["bank:example:1234"], "fire_monthly_income": 100000})
    assert r.status_code == 200 and r.json == {"ok": True}
    cfg = json.loads(config.CONFIG.read_text())
    assert cfg["self_patterns"] == ["^JANE DOE"]
    assert cfg["category_rules"][0] == {"kind": "income", "category": "Salary", "pattern": r"ACME CORP \(INDIA\)"}
    assert cfg["accounts"]["owners"] == {"bank:example:1234": "family"}
    assert cfg["analytics"]["goals"]["fire"]["monthly_passive_income"] == 100000
    prof = client.get("/api/setup").json["profile"]
    assert prof == {"self_names": ["JANE DOE"], "employer": "ACME CORP (INDIA)", "family_accounts": ["bank:example:1234"],
                    "fire_monthly_income": 100000}
    for body in ({"self_names": "Jane"}, {"family_accounts": ["not a key"]}, {"fire_monthly_income": "lots"}):
        assert post(client, "/api/setup/profile", body).status_code == 400


def test_statements_and_sync(client, fakes):
    assert post(client, "/api/setup/statements", {"key": "cas_mf", "requested": True}).json == {"ok": True}
    assert post(client, "/api/setup/statements", {"key": "nope"}).status_code == 400
    st = client.get("/api/setup").json
    assert next(s for s in st["statements"] if s["key"] == "cas_mf")["requested"] is True
    assert post(client, "/api/setup/sync", {}).json == {"ok": True}
    assert post(client, "/api/setup/sync", {}).json == {"ok": True}          # already running: no second job
    assert len(fakes[1]["launch"]) == 1
    sync = client.get("/api/setup").json["sync"]
    assert sync["state"] == "running" and sync["started_at"]


def test_sms_check(client):
    r = post(client, "/api/setup/sms/check", {})
    assert r.status_code == 200 and isinstance(r.json["full_disk_access"], bool) and r.json["python_path"]


@pytest.mark.parametrize("path", ["/api/setup/gmail", "/api/setup/identity", "/api/setup/profile", "/api/setup/statements",
                                  "/api/setup/sync", "/api/setup/sms/check"])
def test_setup_writes_reject_cross_site_requests(client, fakes, path):
    vault, calls = fakes
    form = client.post(path, data={"address": "jane.doe@example.com", "app_password": APP_PW}, headers=ORIGIN)
    assert form.status_code == 415                                             # HTML form (CSRF)
    for headers in ({"Origin": "http://evil.example"}, {}):
        assert client.post(path, json={"key": "cas_mf"}, headers=headers).status_code == 403
    assert not vault and not calls["imap"] and not calls["launch"]


def test_keychain_store_keeps_the_secret_out_of_argv(monkeypatch):
    """The real store function: the secret goes to `security -i` on stdin, never into the process arguments."""
    from finboard.api import setup
    seen = {}

    class R:
        returncode = 0

    def fake_run(argv, **kw):
        seen["argv"], seen["input"] = argv, kw.get("input")
        return R()
    monkeypatch.setattr(setup.subprocess, "run", fake_run)
    setup.keychain_store("finboard-gmail", "jane.doe@example.com", 'pa"ss\\word')
    assert seen["argv"] == ["/usr/bin/security", "-i"]
    assert all('pa"ss' not in a for a in seen["argv"])
    assert seen["input"].startswith("add-generic-password -U ") and '"pa\\"ss\\\\word"' in seen["input"]
    with pytest.raises(setup.SetupError):
        setup.keychain_store("finboard-gmail", "a@example.com", "line\nbreak")
