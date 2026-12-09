"""finboard doctor: each check reports ok/warn/fail with a fix, and never reads a secret."""
import json
from types import SimpleNamespace

from finboard import doctor
from finboard.core import secrets


def test_config_missing_and_invalid(tmp_path):
    tmp_path = tmp_path / "fresh"
    tmp_path.mkdir()
    assert doctor.check_config(tmp_path)["status"] == "fail"
    (tmp_path / "config.json").write_text("{not json")
    c = doctor.check_config(tmp_path)
    assert c["status"] == "fail" and "JSON" in c["detail"] and c["fix"]


def test_config_retired_key_and_empty_mailbox_warn(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"gmail": {"user": ""}, "default_platform": {"Stocks": "SomeBroker"},
                                                      "_comment": "ignored"}))
    c = doctor.check_config(tmp_path)
    assert c["status"] == "warn" and "default_platform" in c["detail"] and "gmail.user" in c["detail"]


def test_config_ok_ignores_comment_only_retired_key(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"gmail": {"user": "jane.doe@example.com"},
                                                      "default_platform": {"_comment": "optional"}}))
    assert doctor.check_config(tmp_path)["status"] == "ok"


def test_mailboxes_include_extra_accounts(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"gmail": {"user": "jane.doe@example.com",
                                                                "accounts": [{"user": "john.doe@example.com"}, {"label": "x"}]}}))
    assert doctor._mailboxes(tmp_path) == ["jane.doe@example.com", "john.doe@example.com"]


def test_ui_built(tmp_path):
    assert doctor.check_ui(tmp_path)["status"] == "fail"
    (tmp_path / "frontend" / "dist").mkdir(parents=True)
    (tmp_path / "frontend" / "dist" / "index.html").write_text("<html></html>")
    assert doctor.check_ui(tmp_path)["status"] == "ok"


def test_node_missing_broken_old(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda n: None)
    assert doctor.check_node()["status"] == "fail"
    monkeypatch.setattr(doctor.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(doctor, "_run", lambda cmd, timeout=10: (134, "dyld: Library not loaded: libfoo.dylib"))
    c = doctor.check_node()
    assert c["status"] == "fail" and "does not start" in c["detail"]
    monkeypatch.setattr(doctor, "_run", lambda cmd, timeout=10: (0, "v16.20.0\n"))
    assert doctor.check_node()["status"] == "fail"
    monkeypatch.setattr(doctor, "_run", lambda cmd, timeout=10: (0, "v20.10.0\n"))       # below Vite's 20.19
    assert doctor.check_node()["status"] == "fail"
    monkeypatch.setattr(doctor, "_run", lambda cmd, timeout=10: (0, "v22.1.0\n"))
    assert doctor.check_node()["status"] == "ok"


def test_keychain_checks_presence_only_and_legacy_names(monkeypatch, tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"gmail": {"user": "jane.doe@example.com"}}))
    calls = []

    def fake_security(cmd, **kw):
        calls.append(cmd)
        svc, acct = cmd[cmd.index("-s") + 1], cmd[cmd.index("-a") + 1]
        present = {("finance-dashboard-gmail", "jane.doe@example.com"), ("finboard-cas", "pan")}
        return SimpleNamespace(returncode=0 if (svc, acct) in present else 44, stdout="")

    monkeypatch.setenv("FINBOARD_SECRETS", "keychain")
    monkeypatch.setattr(secrets, "_security", fake_security)
    out = {c["name"]: c for c in doctor.check_keychain(tmp_path)}
    assert out["gmail password"]["status"] == "ok"            # found under the pre-1.0 service name
    assert out["statement identity"]["status"] == "warn" and "name" in out["statement identity"]["detail"]
    assert all("-w" not in c for c in calls)                    # never reads a secret
    assert "jane.doe" not in out["gmail password"]["detail"]    # address is masked


def test_run_shape_and_render(monkeypatch, tmp_path):
    tmp_path = tmp_path / "fresh"
    tmp_path.mkdir()
    monkeypatch.setattr(doctor, "check_server", lambda: doctor._check("server", "warn", "down", "start it"))
    monkeypatch.setattr(doctor, "check_services", lambda: doctor._check("services", "skip", "n/a"))
    monkeypatch.setattr(doctor, "check_sms", lambda: doctor._check("sms access", "skip", "n/a"))
    monkeypatch.setattr(doctor, "check_keychain", lambda root: [doctor._check("keychain", "skip", "n/a")])
    monkeypatch.setenv("FINBOARD_DB", str(tmp_path / "none.db"))
    r = doctor.run(tmp_path)
    assert r["ok"] is False                                     # no config, no UI
    assert {c["status"] for c in r["checks"]} <= {"ok", "warn", "fail", "skip"}
    text = doctor.render(r)
    assert "FAIL" in text and "fix:" in text and "failing" in text


def test_secrets_off_macos_come_from_a_private_env_file(monkeypatch, tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"gmail": {"user": "jane.doe@example.com"}}))
    env = tmp_path / ".env"
    env.write_text("FINBOARD_GMAIL__JANE_DOE_EXAMPLE_COM=abcdabcdabcdabcd\n")
    env.chmod(0o644)
    monkeypatch.setenv("FINBOARD_SECRETS", "file")
    monkeypatch.setenv("FINBOARD_SECRETS_FILE", str(env))
    out = {c["name"]: c for c in doctor.check_keychain(tmp_path)}
    assert out["secret store"]["status"] == "fail" and "chmod 600" in out["secret store"]["fix"]
    assert out["gmail password"]["status"] == "fail"                 # an open file is ignored, not trusted
    env.chmod(0o600)
    out = {c["name"]: c for c in doctor.check_keychain(tmp_path)}
    assert out["secret store"]["status"] == "ok" and out["gmail password"]["status"] == "ok"
    assert "abcd" not in json.dumps(out)                              # never shows the secret
