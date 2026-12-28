"""
tests/test_config.py — Unit tests for ConfigManager

Run with:  pytest backend/tests/test_config.py -v
"""

import pytest
import yaml
from pathlib import Path
from unittest.mock import MagicMock

from config import ConfigManager, _deep_merge


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def cfg(tmp_path):
    """ConfigManager with a temporary config file."""
    return ConfigManager(config_path=tmp_path / "config.yaml")


# ── Config file recovery ──────────────────────────────────────────────────────

def test_malformed_yaml_backs_up_and_recovers_defaults(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("schedule: [unclosed", encoding="utf-8")
    cfg = ConfigManager(config_path=path)
    assert cfg.schedule_time == "08:00"
    backups = list(tmp_path.glob("config.yaml.broken-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "schedule: [unclosed"
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["schedule"]["time"] == "08:00"


def test_non_mapping_yaml_root_recovers_defaults(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("- not\n- a mapping\n", encoding="utf-8")
    cfg = ConfigManager(config_path=path)
    assert cfg.timezone == "Europe/London"
    assert len(list(tmp_path.glob("config.yaml.broken-*"))) == 1


def test_loaded_max_file_size_allows_zero_and_repairs_negative(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"performance": {"max_file_size_gb": 0}}), encoding="utf-8")
    cfg = ConfigManager(config_path=path)
    assert cfg.max_file_size_bytes == 0

    path.write_text(yaml.safe_dump({"performance": {"max_file_size_gb": -5}}), encoding="utf-8")
    cfg = ConfigManager(config_path=path)
    assert cfg.max_file_size_bytes == 5 * 1024 ** 3


def test_invalid_loaded_fields_are_repaired_and_valid_fields_kept(tmp_path):
    path = tmp_path / "config.yaml"
    data = {
        "ssd_path": "/mnt/keep",
        "schedule": {"time": "25:99", "timezone": "Mars/Phobos"},
        "performance": {"concurrency": 999, "max_file_size_gb": 50},
        "retention": {
            "daily_days": 2, "all_versions_days": 99, "weekly_days": 1,
            "guard_days": 1, "immutable_days": 0, "auto_prune": False,
        },
        "smtp": {
            "host": " bad host ", "port": 99999,
            "user": "not-an-email", "recipients": ["bad"],
        },
        "cloud": {
            "enabled": "yes", "endpoint": "http://insecure.example",
            "allow_http": False, "lock_days": 99999,
        },
        "sources": [
            {"label": "Good", "path": "/data/good", "enabled": True},
            {"label": "", "path": "/data/bad"},
            {"label": "Url", "path": "https://example.com"},
            "not-a-dict",
            {"label": "Good", "path": "/data/duplicate"},
        ],
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    cfg = ConfigManager(config_path=path)

    assert cfg.ssd_path == "/mnt/keep"
    assert cfg.schedule_time == "08:00"
    assert cfg.timezone == "Europe/London"
    assert cfg.concurrency == 4
    assert cfg.max_file_size_bytes == 50 * 1024 ** 3
    assert cfg.retention_daily_days == 2
    assert cfg.retention_all_versions_days == 2
    assert cfg.retention_weekly_days == 2555
    assert cfg.retention_guard_days == 7
    assert cfg.immutable_days == 7
    assert cfg.retention_auto_prune is False
    assert cfg.smtp_host == "smtp.office365.com"
    assert cfg.smtp_port == 587
    assert cfg.smtp_user == ""
    assert cfg.smtp_recipients == []
    assert cfg.cloud_enabled is False
    assert cfg.cloud_endpoint == ""
    assert cfg.cloud_lock_days == 3650
    assert cfg.get_enabled_sources() == [
        {"label": "Good", "path": "/data/good", "enabled": True}
    ]
    backups = list(tmp_path.glob("config.yaml.repaired-*"))
    assert len(backups) == 1
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["ssd_path"] == "/mnt/keep"
    assert saved["schedule"]["time"] == "08:00"
    assert saved["sources"] == [{"label": "Good", "path": "/data/good", "enabled": True}]


def test_invalid_section_type_is_reset_to_defaults(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("smtp: bad\nschedule: []\n", encoding="utf-8")
    cfg = ConfigManager(config_path=path)
    assert cfg.smtp_port == 587
    assert cfg.schedule_time == "08:00"
    assert len(list(tmp_path.glob("config.yaml.repaired-*"))) == 1


# ── Defaults ──────────────────────────────────────────────────────────────────

def test_creates_default_config_when_file_missing(tmp_path):
    cfg = ConfigManager(config_path=tmp_path / "new.yaml")
    assert cfg.schedule_time == "08:00"
    assert cfg.timezone == "Europe/London"


def test_default_config_file_is_written(tmp_path):
    config_file = tmp_path / "new.yaml"
    ConfigManager(config_path=config_file)
    assert config_file.exists()


def test_default_circuit_breaker_threshold(cfg):
    assert cfg.circuit_breaker_threshold == 0.05


def test_default_compliance_years(cfg):
    assert cfg.compliance_years == 7


def test_default_compliance_min_days(cfg):
    assert cfg.compliance_min_days == 7 * 365


def test_default_retention_guard_days_minimum(cfg):
    assert cfg.retention_guard_days >= 7


def test_default_verify_checksums_enabled(cfg):
    assert cfg.verify_checksums is True


def test_default_chunk_size_bytes(cfg):
    assert cfg.chunk_size_bytes == 4 * 1024 * 1024


def test_default_max_file_size_bytes(cfg):
    assert cfg.max_file_size_bytes == 5 * 1024 ** 3


# ── Secrets / encryption ──────────────────────────────────────────────────────

def test_encryption_key_none_when_env_not_set(cfg, monkeypatch):
    monkeypatch.delenv("GHOSTBACKUP_ENCRYPTION_KEY", raising=False)
    assert cfg.encryption_key is None


def test_encryption_key_returns_bytes_when_set(cfg, monkeypatch):
    monkeypatch.setenv("GHOSTBACKUP_ENCRYPTION_KEY", "testkey123")
    assert cfg.encryption_key == b"testkey123"


def test_encryption_enabled_false_without_key(cfg, monkeypatch):
    monkeypatch.delenv("GHOSTBACKUP_ENCRYPTION_KEY", raising=False)
    assert cfg.encryption_enabled is False


def test_encryption_enabled_true_with_key(cfg, monkeypatch):
    monkeypatch.setenv("GHOSTBACKUP_ENCRYPTION_KEY", "testkey123")
    assert cfg.encryption_enabled is True


def test_encryption_enabled_false_when_disabled_in_config(tmp_path, monkeypatch):
    monkeypatch.setenv("GHOSTBACKUP_ENCRYPTION_KEY", "testkey123")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.dump({"encryption": {"enabled": False}}))
    cfg = ConfigManager(config_path=config_file)
    assert cfg.encryption_enabled is False


def test_smtp_password_from_env(cfg, monkeypatch):
    monkeypatch.setenv("GHOSTBACKUP_SMTP_PASSWORD", "secret123")
    assert cfg.smtp_password == "secret123"


def test_smtp_password_empty_when_not_set(cfg, monkeypatch):
    monkeypatch.delenv("GHOSTBACKUP_SMTP_PASSWORD", raising=False)
    assert cfg.smtp_password == ""


# ── Sources ───────────────────────────────────────────────────────────────────

def test_add_site(cfg):
    cfg.add_site({"label": "Accounts", "path": "/data/accounts"})
    sources = cfg.get_enabled_sources()
    assert len(sources) == 1
    assert sources[0]["label"] == "Accounts"


def test_add_site_duplicate_raises(cfg):
    cfg.add_site({"label": "Accounts", "path": "/data/accounts"})
    with pytest.raises(ValueError, match="already exists"):
        cfg.add_site({"label": "Accounts", "path": "/data/other"})


def test_add_site_missing_label_raises(cfg):
    with pytest.raises(ValueError, match="label"):
        cfg.add_site({"path": "/data/accounts"})


def test_validate_update_does_not_apply_changes(cfg):
    with pytest.raises(ValueError, match="concurrency"):
        cfg.validate_update({"concurrency": 0})
    assert cfg.concurrency == 4


def test_add_site_rejects_invalid_sources(cfg):
    invalid_sources = [
        {"label": " ", "path": "/data/a"},
        {"label": "A", "path": " "},
        {"label": "A", "path": "https://example.com/share"},
        {"label": "A", "path": "/data/a\x00b"},
        {"label": "A", "path": "/data/a", "enabled": "yes"},
    ]
    for source in invalid_sources:
        with pytest.raises(ValueError):
            cfg.add_site(source)
    assert cfg.get_enabled_sources() == []


def test_add_site_missing_path_raises(cfg):
    with pytest.raises(ValueError, match="path"):
        cfg.add_site({"label": "Accounts"})


def test_add_site_disabled_by_default_is_false(cfg):
    cfg.add_site({"label": "Accounts", "path": "/data/accounts", "enabled": False})
    assert cfg.get_enabled_sources() == []


def test_remove_site_returns_true(cfg):
    cfg.add_site({"label": "Accounts", "path": "/data/accounts"})
    assert cfg.remove_site("Accounts") is True
    assert cfg.get_enabled_sources() == []


def test_remove_site_not_found_returns_false(cfg):
    assert cfg.remove_site("Nonexistent") is False




def test_update_site_toggles_enabled_state(cfg):
    cfg.add_site({"label": "Accounts", "path": "/data/accounts"})
    updated = cfg.update_site("Accounts", {"enabled": False})
    assert updated["enabled"] is False
    assert cfg.get_enabled_sources() == []


def test_update_site_missing_source_raises(cfg):
    with pytest.raises(ValueError, match="not found"):
        cfg.update_site("Missing", {"enabled": False})


# ── Updates ───────────────────────────────────────────────────────────────────

def test_update_ssd_path(cfg):
    cfg.update({"ssd_path": "/mnt/backup"})
    assert cfg.ssd_path == "/mnt/backup"


def test_update_logs_changed_value_to_audit(cfg):
    manifest = MagicMock()
    cfg.set_manifest(manifest)
    cfg.update({"ssd_path": "/mnt/backup"})
    manifest.log_config_change.assert_called_once_with("ssd_path", "", "/mnt/backup")


def test_update_skips_unchanged_values(cfg):
    manifest = MagicMock()
    cfg.set_manifest(manifest)
    cfg.update({"schedule_time": "08:00"})  # same as default
    manifest.log_config_change.assert_not_called()


def test_update_unknown_key_is_ignored(cfg):
    ignored = cfg.update({"nonexistent_key": "value"})
    assert "nonexistent_key" in ignored


def test_update_known_key_not_in_ignored(cfg):
    ignored = cfg.update({"ssd_path": "/tmp/test"})
    assert "ssd_path" not in ignored


def test_hkdf_salt_returns_default_when_env_not_set(cfg):
    import os
    os.environ.pop("GHOSTBACKUP_HKDF_SALT", None)
    assert cfg.hkdf_salt == b"ghostbackup-stream-v1"


def test_hkdf_salt_reads_from_env(cfg, monkeypatch):
    monkeypatch.setenv("GHOSTBACKUP_HKDF_SALT", "my-custom-salt")
    assert cfg.hkdf_salt == b"my-custom-salt"


def test_update_circuit_breaker_threshold(cfg):
    cfg.update({"circuit_breaker_threshold": 0.10})
    assert cfg.circuit_breaker_threshold == 0.10


# ── Retention ─────────────────────────────────────────────────────────────────

def test_update_retention_valid(cfg):
    cfg.update_retention({"daily_days": 180, "weekly_days": 2555, "guard_days": 7})
    assert cfg.retention_daily_days == 180


def test_update_retention_rejects_below_compliance(cfg):
    with pytest.raises(ValueError, match="compliance minimum"):
        cfg.update_retention({"daily_days": 365, "weekly_days": 100})


def test_update_retention_rejects_guard_below_7(cfg):
    with pytest.raises(ValueError, match="guard_days"):
        cfg.update_retention({
            "daily_days": 365, "weekly_days": 2555, "guard_days": 3,
        })


def test_update_retention_rejects_daily_exceeds_weekly(cfg):
    with pytest.raises(ValueError, match="daily_days cannot exceed"):
        cfg.update_retention({"daily_days": 3000, "weekly_days": 2555})


def test_update_retention_logs_to_audit(cfg):
    manifest = MagicMock()
    cfg.set_manifest(manifest)
    cfg.update_retention({"daily_days": 180, "weekly_days": 2555, "guard_days": 7})
    manifest.log_config_change.assert_called_once()


# ── _validate_update ─────────────────────────────────────────────────────────

def test_validate_update_rejects_bad_schedule_time(cfg):
    with pytest.raises(ValueError, match="schedule_time"):
        cfg.update({"schedule_time": "25:00"})


def test_validate_update_rejects_invalid_timezone(cfg):
    with pytest.raises(ValueError, match="timezone"):
        cfg.update({"timezone": "Mars/Phobos"})


def test_validate_update_rejects_concurrency_out_of_range(cfg):
    with pytest.raises(ValueError, match="concurrency"):
        cfg.update({"concurrency": 0})
    with pytest.raises(ValueError, match="concurrency"):
        cfg.update({"concurrency": 33})


def test_validate_update_rejects_negative_max_file_size(cfg):
    with pytest.raises(ValueError, match="max_file_size_gb"):
        cfg.update({"max_file_size_gb": -1})


def test_validate_update_allows_unlimited_and_large_max_file_size(cfg):
    cfg.update({"max_file_size_gb": 0})
    assert cfg.max_file_size_bytes == 0
    cfg.update({"max_file_size_gb": 1024})
    assert cfg.max_file_size_bytes == 1024 * 1024 ** 3


def test_validate_update_rejects_circuit_breaker_out_of_range(cfg):
    with pytest.raises(ValueError, match="circuit_breaker_threshold"):
        cfg.update({"circuit_breaker_threshold": -0.1})
    with pytest.raises(ValueError, match="circuit_breaker_threshold"):
        cfg.update({"circuit_breaker_threshold": 1.1})


def test_validate_update_rejects_bad_exclude_patterns(cfg):
    with pytest.raises(ValueError, match="exclude_patterns"):
        cfg.update({"exclude_patterns": "*.tmp"})


def test_validate_update_accepts_valid_values(cfg):
    cfg.update({
        "schedule_time": "09:30",
        "timezone": "UTC",
        "concurrency": 8,
        "max_file_size_gb": 0,
        "circuit_breaker_threshold": 0.1,
        "exclude_patterns": ["*.tmp", "~$*"],
    })
    assert cfg.schedule_time == "09:30"
    assert cfg.timezone == "UTC"
    assert cfg.concurrency == 8


# ── Safe export ───────────────────────────────────────────────────────────────

def test_to_dict_safe_excludes_smtp_password(cfg):
    safe = cfg.to_dict_safe()
    assert "password" not in safe.get("smtp", {})


def test_to_dict_safe_includes_encryption_active(cfg, monkeypatch):
    monkeypatch.delenv("GHOSTBACKUP_ENCRYPTION_KEY", raising=False)
    safe = cfg.to_dict_safe()
    assert "encryption_active" in safe
    assert safe["encryption_active"] is False


def test_to_dict_safe_includes_compliance_min_days(cfg):
    safe = cfg.to_dict_safe()
    assert safe["compliance_min_days"] == 7 * 365


def test_to_dict_safe_reports_default_salt_inactive(cfg, monkeypatch):
    monkeypatch.setattr(
        ConfigManager, "hkdf_salt", property(lambda self: b"ghostbackup-stream-v1")
    )
    assert cfg.to_dict_safe()["hkdf_salt_active"] is False


def test_to_dict_safe_reports_custom_salt_active(cfg, monkeypatch):
    monkeypatch.setattr(ConfigManager, "hkdf_salt", property(lambda self: b"custom-salt"))
    assert cfg.to_dict_safe()["hkdf_salt_active"] is True


# ── Deep merge ────────────────────────────────────────────────────────────────

def test_deep_merge_partial_override_preserves_other_keys(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.dump({"schedule": {"time": "09:30"}}))
    cfg = ConfigManager(config_path=config_file)
    assert cfg.schedule_time == "09:30"
    assert cfg.timezone == "Europe/London"  # default preserved


def test_deep_merge_top_level_override(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.dump({"ssd_path": "/mnt/ssd1"}))
    cfg = ConfigManager(config_path=config_file)
    assert cfg.ssd_path == "/mnt/ssd1"


def test_deep_merge_utility_merges_dicts():
    base     = {"a": {"x": 1, "y": 2}, "b": 10}
    override = {"a": {"x": 99},        "b": 20}
    _deep_merge(base, override)
    assert base["a"]["x"] == 99
    assert base["a"]["y"] == 2
    assert base["b"] == 20


def test_deep_merge_does_not_return_value():
    base = {"a": 1}
    result = _deep_merge(base, {"b": 2})
    assert result is None


# ── SMTP ──────────────────────────────────────────────────────────────────────

def test_update_smtp_rejects_invalid_values_without_saving(tmp_path):
    path = tmp_path / "config.yaml"
    cfg = ConfigManager(config_path=path)
    before = cfg.to_dict_safe()["smtp"]
    invalid_smtp = [
        {"host": ""},
        {"host": "bad host"},
        {"port": 0},
        {"port": 70000},
        {"port": True},
        {"user": "not-an-email"},
        {"recipients": ["bad"]},
        {"recipients": "a@b.co"},
    ]
    for smtp in invalid_smtp:
        with pytest.raises(ValueError):
            cfg.update_smtp(smtp)
        assert cfg.to_dict_safe()["smtp"] == before
        reloaded = ConfigManager(config_path=path)
        assert reloaded.to_dict_safe()["smtp"] == before


def test_update_smtp_allows_empty_user_and_recipients(cfg):
    cfg.update_smtp({
        "host": "smtp.example.com", "port": 2525,
        "user": "", "recipients": [],
    })
    assert cfg.smtp_host == "smtp.example.com"
    assert cfg.smtp_port == 2525
    assert cfg.smtp_user == ""
    assert cfg.smtp_recipients == []


def test_update_smtp_does_not_persist_password(cfg):
    cfg.update_smtp({
        "host": "smtp.gmail.com", "port": 587,
        "user": "test@test.com",  "password": "should_not_be_saved",
    })
    safe = cfg.to_dict_safe()
    assert "password" not in safe.get("smtp", {})


def test_update_smtp_does_not_mutate_caller_dict(cfg):
    """update_smtp() must not remove 'password' from the dict the caller passed in."""
    caller_dict = {
        "host": "smtp.gmail.com", "port": 587,
        "user": "test@test.com",  "password": "original_secret",
    }
    cfg.update_smtp(caller_dict)
    assert "password" in caller_dict
    assert caller_dict["password"] == "original_secret"


# ── Keyring integration ──────────────────────────────────────────────────────

import config as config_mod


class _FakeKeyring:
    """Minimal keyring stand-in for unit tests."""

    def __init__(self, store: dict | None = None):
        self._store: dict = store or {}

    def get_password(self, service: str, username: str) -> str | None:
        return self._store.get((service, username))

    def set_password(self, service: str, username: str, value: str) -> None:
        self._store[(service, username)] = value


class TestKeyringIntegration:

    def test_encryption_key_from_keyring(self, tmp_path, monkeypatch):
        """When keyring holds the key, config returns it as bytes."""
        monkeypatch.delenv("GHOSTBACKUP_ENCRYPTION_KEY", raising=False)
        fake = _FakeKeyring({("GhostBackup", "encryption_key"): "kr-secret"})
        monkeypatch.setattr(config_mod, "_keyring", fake)
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        assert cfg.encryption_key == b"kr-secret"

    def test_encryption_key_env_fallback(self, tmp_path, monkeypatch):
        """When keyring is unavailable, env var is used."""
        monkeypatch.setattr(config_mod, "_keyring", None)
        monkeypatch.setenv("GHOSTBACKUP_ENCRYPTION_KEY", "env-secret")
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        assert cfg.encryption_key == b"env-secret"

    def test_smtp_password_from_keyring(self, tmp_path, monkeypatch):
        """SMTP password retrieved from keyring when available."""
        monkeypatch.delenv("GHOSTBACKUP_SMTP_PASSWORD", raising=False)
        fake = _FakeKeyring({("GhostBackup", "smtp_password"): "kr-smtp"})
        monkeypatch.setattr(config_mod, "_keyring", fake)
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        assert cfg.smtp_password == "kr-smtp"

    def test_key_storage_method_keyring(self, tmp_path, monkeypatch):
        """key_storage_method returns 'keyring' when keyring module is active."""
        monkeypatch.setattr(config_mod, "_keyring", _FakeKeyring())
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        assert cfg.key_storage_method == "keyring"

    def test_key_storage_method_env(self, tmp_path, monkeypatch):
        """key_storage_method returns 'env' when keyring is unavailable."""
        monkeypatch.setattr(config_mod, "_keyring", None)
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        assert cfg.key_storage_method == "env"


def test_retention_auto_prune_defaults_on(cfg):
    assert cfg.retention_auto_prune is True


def test_update_retention_can_turn_auto_prune_off(cfg):
    cfg.update_retention({
        "daily_days": 365, "weekly_days": 2555, "guard_days": 7,
        "auto_prune": False,
    })
    assert cfg.retention_auto_prune is False


def test_default_all_versions_days(cfg):
    assert cfg.retention_all_versions_days == 30


def test_default_fast_watcher(cfg):
    assert cfg.watcher_enabled is True
    assert cfg.watcher_debounce_seconds == 5
    assert cfg.watcher_cooldown_seconds == 30


def test_watcher_enabled_persists(tmp_path):
    cfg = ConfigManager(config_path=tmp_path / "config.yaml")
    assert cfg.update({"watcher_enabled": False}) == []
    reloaded = ConfigManager(config_path=tmp_path / "config.yaml")
    assert reloaded.watcher_enabled is False
    with pytest.raises(ValueError, match="watcher_enabled"):
        cfg.update({"watcher_enabled": "no"})


def test_update_retention_all_versions_days(cfg):
    cfg.update_retention({
        "daily_days": 365, "weekly_days": 2555, "guard_days": 7,
        "all_versions_days": 14,
    })
    assert cfg.retention_all_versions_days == 14


def test_update_retention_rejects_bad_all_versions_days(cfg):
    with pytest.raises(ValueError, match="all_versions_days"):
        cfg.update_retention({
            "daily_days": 365, "weekly_days": 2555, "guard_days": 7,
            "all_versions_days": 0,
        })
    with pytest.raises(ValueError, match="all_versions_days"):
        cfg.update_retention({
            "daily_days": 365, "weekly_days": 2555, "guard_days": 7,
            "all_versions_days": 400,
        })


# ── Central console agent settings ────────────────────────────────────────────

class TestConsoleConfig:
    def test_defaults_and_properties(self, tmp_path):
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        assert cfg.console_enabled is False
        assert cfg.console_url == ""
        assert cfg.console_agent_name == ""
        assert cfg.console_allow_http is False
        assert cfg.console_interval_seconds == 60
        assert cfg.console_agent_token == ""

    def test_update_console_settings(self, tmp_path):
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        cfg.update({
            "console_enabled": True,
            "console_url": "https://console.example.com/",
            "console_agent_name": "Front Desk",
            "console_interval_seconds": 30,
        })
        reloaded = ConfigManager(config_path=tmp_path / "config.yaml")
        assert reloaded.console_enabled is True
        assert reloaded.console_url == "https://console.example.com"
        assert reloaded.console_agent_name == "Front Desk"
        assert reloaded.console_interval_seconds == 30

    def test_http_url_requires_allow_http(self, tmp_path):
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        with pytest.raises(ValueError, match="http://"):
            cfg.update({"console_url": "http://127.0.0.1:8780"})
        cfg.update({"console_url": "http://127.0.0.1:8780/", "console_allow_http": True})
        assert cfg.console_url == "http://127.0.0.1:8780"
        assert cfg.console_allow_http is True

    def test_invalid_console_values_rejected(self, tmp_path):
        cfg = ConfigManager(config_path=tmp_path / "config.yaml")
        for updates in (
            {"console_url": "ftp://console"},
            {"console_enabled": "yes"},
            {"console_allow_http": 1},
            {"console_agent_name": 123},
            {"console_agent_name": "x" * 81},
            {"console_interval_seconds": 5},
            {"console_interval_seconds": 4000},
            {"console_interval_seconds": True},
        ):
            with pytest.raises(ValueError):
                cfg.update(updates)

    def test_interval_clamped_when_loaded_from_file(self, tmp_path):
        path = tmp_path / "config.yaml"
        path.write_text("console:\n  interval_seconds: 2\n", encoding="utf-8")
        cfg = ConfigManager(config_path=path)
        assert cfg.console_interval_seconds == 15
        path.write_text("console:\n  interval_seconds: 99999\n", encoding="utf-8")
        cfg2 = ConfigManager(config_path=path)
        assert cfg2.console_interval_seconds == 3600
        path.write_text("console:\n  interval_seconds: nope\n", encoding="utf-8")
        cfg3 = ConfigManager(config_path=path)
        assert cfg3.console_interval_seconds == 60
