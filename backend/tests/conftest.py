import json

import pytest


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Tests never touch your real config.json or database."""
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"primary_accounts": {"Axis": "9999"}, "category_rules": [], "self_patterns": ["^JANE DOE"]}))
    from finboard.core import config
    monkeypatch.setattr(config, "CONFIG", cfg)
    yield
