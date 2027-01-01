"""
config.py — GhostBackup Configuration Manager

Loads configuration from a YAML file, provides typed property access,
and enforces compliance constraints. Secrets (SMTP password, encryption key)
are read exclusively from environment variables and never persisted to disk.
"""

import logging
import os
import re
import shutil
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Optional
from zoneinfo import available_timezones

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, Field

from network_target import is_unc_path, validate_unc_path

logger = logging.getLogger("config")

_keyring: Any = None
try:
    import keyring as _keyring_module  # type: ignore[import-untyped]
    _keyring = _keyring_module
    logger.info("Keyring available — secrets can use the system credential store")
except ImportError:
    logger.info("Keyring not installed — using environment variables for secrets")

CONFIG_PATH = Path(os.getenv("GHOSTBACKUP_CONFIG", "config/config.yaml"))
CANARY_FILENAME = ".ghostbackup-canary"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _valid_email(value: Any) -> bool:
    return isinstance(value, str) and len(value) <= 254 and bool(EMAIL_RE.fullmatch(value))


def _is_windows() -> bool:
    return os.name == "nt"


def _supports_smb() -> bool:
    return os.name == "nt" or sys.platform == "darwin"


def _validate_source(label: Any, path: Any) -> tuple[str, str]:
    if not isinstance(label, str) or not label.strip():
        raise ValueError("Source requires a label")
    label = label.strip()
    if len(label) > 120 or any(ord(ch) < 32 or ord(ch) == 127 for ch in label):
        raise ValueError("Source label is invalid")
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Source requires a path")
    path = path.strip()
    if "\x00" in path or path.lower().startswith(("http://", "https://")):
        raise ValueError("Source path must be a local filesystem path, not a URL")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise ValueError("Source path is invalid")
    return label, path


def _validate_smtp_settings(smtp: dict) -> None:
    host = smtp.get("host")
    if (
        not isinstance(host, str)
        or not host.strip()
        or any(ch.isspace() for ch in host)
        or any(ch in host for ch in "\r\n\x00")
    ):
        raise ValueError("SMTP host must be a non-empty hostname without spaces")
    port = smtp.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError("SMTP port must be an integer between 1 and 65535")
    if "use_tls" in smtp and not isinstance(smtp["use_tls"], bool):
        raise ValueError("SMTP use_tls must be true or false")
    user = smtp.get("user", "")
    if not isinstance(user, str):
        raise ValueError("SMTP user must be a string")
    if user.strip() and not _valid_email(user.strip()):
        raise ValueError("SMTP user must be a valid email address or empty")
    recipients = smtp.get("recipients", [])
    if not isinstance(recipients, list):
        raise ValueError("SMTP recipients must be a list of email addresses")
    for item in recipients:
        if not isinstance(item, str) or not _valid_email(item.strip()):
            raise ValueError(f"Invalid email address: {str(item)[:60]}")

DEFAULTS: dict = {
    "ssd_path":           "",
    "secondary_ssd_path": "",
    "smb_primary_username":   "",
    "smb_secondary_username": "",

    "encryption": {
        "enabled": True,
    },

    "schedule": {
        "time":                "08:00",
        "timezone":            "Europe/London",
        "max_job_minutes":     240,
        "retry_count":         3,
        "retry_delay_minutes": 30,
    },

    "performance": {
        "concurrency":      4,
        "max_file_size_gb": 5,
        "chunk_size_mb":    4,
    },

    "backup": {
        "verify_checksums": True,
        "vss_enabled":      True,
        "dedup_enabled":    True,
        "compression_level": 3,
        "version_count":    5,
        "exclude_patterns": [
            "~$*", "*.tmp", "Thumbs.db", ".DS_Store",
            "desktop.ini", "*.lnk", "pagefile.sys", "hiberfil.sys",
            "node_modules", ".git", "__pycache__", "*.pyc",
            ".venv", "venv", ".env",
        ],
    },

    "retention": {
        "daily_days":       365,
        "all_versions_days": 30,
        "weekly_days":      2555,
        "compliance_years": 7,
        "guard_days":       7,
        "immutable_days":   7,
        "auto_prune":       True,
    },

    "smtp": {
        "host":       "smtp.office365.com",
        "port":       587,
        "use_tls":    True,
        "user":       "",
        "recipients": [],
    },

    "logging": {
        "level":          "INFO",
        "retention_days": 365,
        "log_dir":        "logs",
    },

    "cloud": {
        "enabled":           False,
        "endpoint":          "",
        "region":            "auto",
        "bucket":            "",
        "prefix":            "ghostbackup",
        "access_key_id":     "",
        "path_style":        True,
        "allow_http":        False,
        "sync_after_backup": True,
        "lock_days":         30,
    },

    "security": {
        "ransomware_guard":     True,
        "mass_change_guard":    True,
        "ransom_extensions":    True,
        "canary_files":         True,
        "mass_change_percent":  30,
        "mass_change_min_files": 25,
    },

    "offline": {
        "enabled":    False,
        "path":       "",
        "auto_eject": True,
    },

    "console": {
        "enabled":          False,
        "url":              "",
        "agent_name":       "",
        "allow_http":       False,
        "interval_seconds": 60,
    },

    "sources": [],

    "circuit_breaker_threshold": 0.05,

    "watcher": {
        "enabled": True,
        "debounce_seconds": 5,
        "cooldown_seconds": 30,
    },

    "restore_drill": {
        "enabled": True,
        "interval_days": 30,
        "files_count": 3,
        "email_report": True,
    },
}


class SourceConfig(BaseModel):
    """Validated representation of a single backup source folder."""
    label:   str
    path:    str
    enabled: bool = True


class ConfigManager:
    """
    Loads, validates, and provides typed access to GhostBackup configuration.
    Secrets (SMTP password, encryption key) are always read from env vars only.
    """

    def __init__(self, config_path: Path = CONFIG_PATH):
        self._path = config_path
        self._data: dict[str, Any] = deepcopy(DEFAULTS)
        self._manifest_ref = None
        self._load()
        logger.info(f"Config loaded from {self._path}")

    def set_manifest(self, manifest) -> None:
        """Inject ManifestDB reference so config changes are logged to the audit trail."""
        self._manifest_ref = manifest

    # ── Load / save ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        if self._path.exists():
            try:
                with open(self._path, "r", encoding="utf-8") as f:
                    user_cfg = yaml.safe_load(f)
            except (yaml.YAMLError, UnicodeDecodeError, OSError) as exc:
                self._recover_broken_config(str(exc))
                return
            if user_cfg is None:
                user_cfg = {}
            if not isinstance(user_cfg, dict):
                self._recover_broken_config("config root must be a mapping")
                return
            _deep_merge(self._data, user_cfg)
            repaired = self._sanitize_loaded_config()
            if repaired:
                try:
                    backup = self._backup_config_file("repaired")
                    logger.warning(
                        f"Config file {self._path} had invalid values for "
                        f"{', '.join(repaired)} — repaired to defaults. "
                        f"Old file saved as {backup}."
                    )
                except OSError as exc:
                    logger.warning(
                        f"Config file {self._path} had invalid values for "
                        f"{', '.join(repaired)} — repaired in memory; "
                        f"could not back up old file: {exc}"
                    )
                try:
                    self._save()
                except OSError as exc:
                    logger.warning(f"Could not save repaired config to {self._path}: {exc}")
        else:
            logger.warning(f"Config not found at {self._path} — using defaults")
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._save()

    @property
    def config_path(self) -> Path:
        return self._path

    def _backup_config_file(self, suffix: str) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup = self._path.with_name(f"{self._path.name}.{suffix}-{stamp}")
        counter = 1
        while backup.exists():
            backup = self._path.with_name(f"{self._path.name}.{suffix}-{stamp}-{counter}")
            counter += 1
        shutil.copy2(self._path, backup)
        return backup

    def _recover_broken_config(self, reason: str) -> None:
        self._data = deepcopy(DEFAULTS)
        try:
            backup = self._backup_config_file("broken")
            logger.warning(
                f"Config file {self._path} is invalid ({reason}) — using defaults. "
                f"Old file saved as {backup}."
            )
        except OSError as exc:
            logger.warning(
                f"Config file {self._path} is invalid ({reason}) — using defaults in memory; "
                f"could not back up old file: {exc}"
            )
            return
        try:
            self._save()
        except OSError as exc:
            logger.warning(f"Could not write default config to {self._path}: {exc}")

    def _sanitize_loaded_config(self) -> list[str]:
        """Replace invalid loaded fields so bad config.yaml values cannot crash startup."""
        repaired: list[str] = []

        def is_int(value: Any) -> bool:
            return isinstance(value, int) and not isinstance(value, bool)

        def reset(section: str, key: str) -> None:
            self._data[section][key] = deepcopy(DEFAULTS[section][key])
            repaired.append(f"{section}.{key}")

        def check(section: str, key: str, valid) -> None:
            if not valid(self._data[section].get(key)):
                reset(section, key)

        for key in ("ssd_path", "secondary_ssd_path"):
            value = self._data.get(key)
            if not (
                isinstance(value, str)
                and "\x00" not in value
                and not value.lower().startswith(("http://", "https://"))
            ):
                self._data[key] = deepcopy(DEFAULTS[key])
                repaired.append(key)
                continue
            if is_unc_path(value):
                if not _supports_smb():
                    self._data[key] = ""
                    repaired.append(key)
                    continue
                try:
                    self._data[key] = validate_unc_path(value)
                except ValueError:
                    self._data[key] = ""
                    repaired.append(key)

        for key in ("smb_primary_username", "smb_secondary_username"):
            value = self._data.get(key, "")
            if (
                not isinstance(value, str)
                or len(value) > 256
                or "\x00" in value
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            ):
                self._data[key] = ""
                repaired.append(key)
            else:
                self._data[key] = value.strip()

        for section, defaults in DEFAULTS.items():
            if isinstance(defaults, dict) and not isinstance(self._data.get(section), dict):
                self._data[section] = deepcopy(defaults)
                repaired.append(section)

        check("encryption", "enabled", lambda v: isinstance(v, bool))
        if not self._data["encryption"]["enabled"]:
            for key in ("ssd_path", "secondary_ssd_path"):
                if is_unc_path(self._data.get(key, "")):
                    self._data[key] = ""
                    repaired.append(key)

        check("schedule", "time", lambda v: isinstance(v, str) and bool(
            re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v)))
        check("schedule", "timezone", lambda v: isinstance(v, str) and v in available_timezones())
        check("schedule", "max_job_minutes", lambda v: is_int(v) and v >= 1)
        check("schedule", "retry_count", lambda v: is_int(v) and v >= 0)
        check("schedule", "retry_delay_minutes", lambda v: is_int(v) and v >= 0)

        check("performance", "concurrency", lambda v: is_int(v) and 1 <= v <= 32)
        check("performance", "max_file_size_gb", lambda v: is_int(v) and v >= 0)
        check("performance", "chunk_size_mb", lambda v: is_int(v) and 1 <= v <= 1024)

        for key in ("verify_checksums", "vss_enabled", "dedup_enabled"):
            check("backup", key, lambda v: isinstance(v, bool))
        value = self._data["backup"].get("compression_level")
        if is_int(value):
            clamped = max(0, min(22, value))
            if clamped != value:
                self._data["backup"]["compression_level"] = clamped
                repaired.append("backup.compression_level")
        else:
            reset("backup", "compression_level")
        check("backup", "version_count", lambda v: is_int(v) and v >= 1)
        check("backup", "exclude_patterns", lambda v: isinstance(v, list) and all(
            isinstance(p, str) for p in v))

        check("retention", "daily_days", lambda v: is_int(v) and v >= 1)
        check("retention", "all_versions_days", lambda v: is_int(v) and v >= 1)
        check("retention", "weekly_days", lambda v: is_int(v) and v >= 1)
        check("retention", "compliance_years", lambda v: is_int(v) and v >= 1)
        check("retention", "guard_days", lambda v: is_int(v) and v >= 7)
        check("retention", "immutable_days", lambda v: is_int(v) and v >= 7)
        check("retention", "auto_prune", lambda v: isinstance(v, bool))
        retention = self._data["retention"]
        if retention["all_versions_days"] > retention["daily_days"]:
            retention["all_versions_days"] = min(
                DEFAULTS["retention"]["all_versions_days"], retention["daily_days"])
            repaired.append("retention.all_versions_days")
        min_weekly = retention["compliance_years"] * 365
        if retention["weekly_days"] < min_weekly:
            retention["weekly_days"] = max(
                DEFAULTS["retention"]["weekly_days"], min_weekly)
            repaired.append("retention.weekly_days")
        if retention["daily_days"] > retention["weekly_days"]:
            retention["daily_days"] = min(
                DEFAULTS["retention"]["daily_days"], retention["weekly_days"])
            repaired.append("retention.daily_days")

        smtp = self._data["smtp"]
        host = smtp.get("host")
        if (
            not isinstance(host, str)
            or not host.strip()
            or any(ch.isspace() for ch in host)
            or any(ch in host for ch in "\r\n\x00")
        ):
            reset("smtp", "host")
        check("smtp", "port", lambda v: is_int(v) and 1 <= v <= 65535)
        check("smtp", "use_tls", lambda v: isinstance(v, bool))
        check("smtp", "user", lambda v: isinstance(v, str) and (
            not v.strip() or _valid_email(v.strip())))
        check("smtp", "recipients", lambda v: isinstance(v, list) and all(
            isinstance(r, str) and _valid_email(r.strip()) for r in v))

        check("logging", "level", lambda v: isinstance(v, str) and v.upper() in {
            "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
        check("logging", "retention_days", lambda v: is_int(v) and v >= 1)
        check("logging", "log_dir", lambda v: isinstance(v, str) and bool(v.strip())
              and "\x00" not in v)

        for key in ("enabled", "path_style", "allow_http", "sync_after_backup"):
            check("cloud", key, lambda v: isinstance(v, bool))
        check("cloud", "endpoint", lambda v: isinstance(v, str) and (
            not v.strip() or bool(re.match(r"^https?://", v.strip(), re.IGNORECASE))))
        if (
            self._data["cloud"]["allow_http"] is not True
            and str(self._data["cloud"].get("endpoint", "")).strip().lower().startswith("http://")
        ):
            reset("cloud", "endpoint")
        check("cloud", "region", lambda v: isinstance(v, str))
        check("cloud", "bucket", lambda v: isinstance(v, str) and not any(
            ch.isspace() or ch in "/\\\x00" for ch in v))

        def valid_prefix(v: Any) -> bool:
            if not isinstance(v, str):
                return False
            raw = v.strip("/")
            return not raw or (
                "\\" not in raw and "\x00" not in raw
                and all(part not in ("", ".", "..") for part in raw.split("/"))
            )

        check("cloud", "prefix", valid_prefix)
        check("cloud", "access_key_id", lambda v: isinstance(v, str))
        value = self._data["cloud"].get("lock_days")
        if is_int(value):
            clamped = max(0, min(3650, value))
            if clamped != value:
                self._data["cloud"]["lock_days"] = clamped
                repaired.append("cloud.lock_days")
        else:
            reset("cloud", "lock_days")

        for key in (
            "ransomware_guard", "mass_change_guard", "ransom_extensions", "canary_files"
        ):
            check("security", key, lambda v: isinstance(v, bool))
        for key, low, high in (
            ("mass_change_percent", 1, 100), ("mass_change_min_files", 1, 100000)
        ):
            value = self._data["security"].get(key)
            if is_int(value):
                clamped = max(low, min(high, value))
                if clamped != value:
                    self._data["security"][key] = clamped
                    repaired.append(f"security.{key}")
            else:
                reset("security", key)

        check("offline", "enabled", lambda v: isinstance(v, bool))
        check("offline", "auto_eject", lambda v: isinstance(v, bool))

        def valid_offline_path(v: Any) -> bool:
            if not isinstance(v, str):
                return False
            stripped = v.strip()
            if "\x00" in v or stripped.lower().startswith(("http://", "https://")):
                return False
            return not stripped or Path(stripped).is_absolute()

        check("offline", "path", valid_offline_path)
        if (
            self._data["offline"]["enabled"] is True
            and not str(self._data["offline"].get("path", "")).strip()
        ):
            self._data["offline"]["enabled"] = False
            repaired.append("offline.enabled")

        check("console", "enabled", lambda v: isinstance(v, bool))
        check("console", "allow_http", lambda v: isinstance(v, bool))
        check("console", "url", lambda v: isinstance(v, str) and (
            not v.strip() or bool(re.match(r"^https?://", v.strip(), re.IGNORECASE))))
        if (
            self._data["console"]["allow_http"] is not True
            and str(self._data["console"].get("url", "")).strip().lower().startswith("http://")
        ):
            reset("console", "url")
        check("console", "agent_name", lambda v: isinstance(v, str) and len(v.strip()) <= 80)
        value = self._data["console"].get("interval_seconds")
        if is_int(value):
            clamped = max(15, min(3600, value))
            if clamped != value:
                self._data["console"]["interval_seconds"] = clamped
                repaired.append("console.interval_seconds")
        else:
            reset("console", "interval_seconds")

        check("watcher", "enabled", lambda v: isinstance(v, bool))
        check("watcher", "debounce_seconds", lambda v: is_int(v) and v >= 1)
        check("watcher", "cooldown_seconds", lambda v: is_int(v) and v >= 0)

        value = self._data.get("circuit_breaker_threshold")
        if not (
            isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0.0 <= value <= 1.0
        ):
            self._data["circuit_breaker_threshold"] = deepcopy(
                DEFAULTS["circuit_breaker_threshold"])
            repaired.append("circuit_breaker_threshold")

        raw_sources = self._data.get("sources")
        if not isinstance(raw_sources, list):
            self._data["sources"] = []
            repaired.append("sources")
        else:
            clean_sources = []
            seen_labels: set[str] = set()
            changed = False
            for idx, item in enumerate(raw_sources):
                if not isinstance(item, dict):
                    repaired.append(f"sources[{idx}]")
                    changed = True
                    continue
                try:
                    label, path = _validate_source(
                        item.get("label") or item.get("name"), item.get("path"))
                except ValueError:
                    repaired.append(f"sources[{idx}]")
                    changed = True
                    continue
                if label in seen_labels:
                    repaired.append(f"sources[{idx}]")
                    changed = True
                    continue
                enabled = item.get("enabled", True)
                if not isinstance(enabled, bool):
                    enabled = True
                    repaired.append(f"sources[{idx}].enabled")
                    changed = True
                seen_labels.add(label)
                clean_item = {**item, "label": label, "path": path, "enabled": enabled}
                if clean_item != item:
                    changed = True
                clean_sources.append(clean_item)
            if changed:
                self._data["sources"] = clean_sources

        return repaired

    def _save(self) -> None:
        safe = deepcopy(self._data)
        safe.pop("_secrets", None)
        with open(self._path, "w", encoding="utf-8") as f:
            yaml.dump(safe, f, default_flow_style=False, allow_unicode=True)

    # ── Secrets (keyring → env var fallback, never persisted to config) ────────

    _KEYRING_SERVICE = "GhostBackup"

    @staticmethod
    def _get_secret(keyring_username: str, env_var: str) -> str:
        """Try keyring first, then fall back to the environment variable."""
        if _keyring is not None:
            try:
                value = _keyring.get_password(
                    ConfigManager._KEYRING_SERVICE, keyring_username,
                )
                if value is not None:
                    return value
            except Exception:
                logger.debug("Keyring lookup failed for %s — falling back to env", keyring_username)
        return os.getenv(env_var, "")

    @staticmethod
    def save_secret(keyring_username: str, value: str) -> bool:
        """Save a secret to keyring if available. Returns True on success."""
        if _keyring is None:
            logger.warning("Keyring not available — cannot save secret")
            return False
        try:
            _keyring.set_password(
                ConfigManager._KEYRING_SERVICE, keyring_username, value,
            )
            return True
        except Exception as exc:
            logger.error("Failed to save secret to keyring: %s", exc)
            return False

    @property
    def key_storage_method(self) -> str:
        """Return 'keyring' when keyring is active, otherwise 'env'."""
        return "keyring" if _keyring is not None else "env"

    @property
    def smtp_password(self) -> str:
        return self._get_secret("smtp_password", "GHOSTBACKUP_SMTP_PASSWORD")

    @property
    def encryption_key(self) -> Optional[bytes]:
        """
        Encryption key loaded from keyring or GHOSTBACKUP_ENCRYPTION_KEY env var.
        Returns bytes if set, None otherwise. Never read from config.yaml.
        """
        raw = self._get_secret("encryption_key", "GHOSTBACKUP_ENCRYPTION_KEY")
        return raw.encode() if raw else None

    @property
    def hkdf_salt(self) -> bytes:
        """
        Per-installation HKDF salt from keyring or GHOSTBACKUP_HKDF_SALT env var.
        Falls back to the legacy hardcoded salt for backward compatibility with existing
        encrypted backups. Set this on new installations for stronger key isolation.
        """
        raw = self._get_secret("hkdf_salt", "GHOSTBACKUP_HKDF_SALT")
        if raw:
            return raw.encode()
        return b"ghostbackup-stream-v1"

    # ── SSD ───────────────────────────────────────────────────────────────────

    @property
    def ssd_path(self) -> str:
        return self._data.get("ssd_path", "")

    @property
    def ssd_path_obj(self) -> Optional[Path]:
        p = self.ssd_path
        return Path(p) if p else None

    @property
    def secondary_ssd_path(self) -> str:
        return self._data.get("secondary_ssd_path", "")

    @property
    def smb_primary_username(self) -> str:
        return str(self._data.get("smb_primary_username", "") or "")

    @property
    def smb_secondary_username(self) -> str:
        return str(self._data.get("smb_secondary_username", "") or "")

    @property
    def smb_primary_password(self) -> str:
        return self._get_secret("smb_primary_password", "GHOSTBACKUP_SMB_PRIMARY_PASSWORD")

    @property
    def smb_secondary_password(self) -> str:
        return self._get_secret("smb_secondary_password", "GHOSTBACKUP_SMB_SECONDARY_PASSWORD")

    # ── Encryption ────────────────────────────────────────────────────────────

    @property
    def encryption_config_enabled(self) -> bool:
        """True when encryption is enabled in config (regardless of whether key is set)."""
        return self._data.get("encryption", {}).get("enabled", True)

    @property
    def encryption_enabled(self) -> bool:
        """True only when encryption is enabled in config AND the key is set."""
        return bool(self.encryption_config_enabled and self.encryption_key)

    # ── Cloud (S3-compatible offsite storage) ─────────────────────────────────

    @property
    def cloud_enabled(self) -> bool:
        return bool(self._data.get("cloud", {}).get("enabled", False))

    @property
    def cloud_endpoint(self) -> str:
        return str(self._data.get("cloud", {}).get("endpoint", "") or "").strip()

    @property
    def cloud_region(self) -> str:
        return str(self._data.get("cloud", {}).get("region", "auto") or "auto").strip() or "auto"

    @property
    def cloud_bucket(self) -> str:
        return str(self._data.get("cloud", {}).get("bucket", "") or "").strip()

    @property
    def cloud_prefix(self) -> str:
        raw = str(self._data.get("cloud", {}).get("prefix", "ghostbackup") or "ghostbackup")
        prefix = raw.strip("/")
        return prefix or "ghostbackup"

    @property
    def cloud_access_key_id(self) -> str:
        return os.getenv("GHOSTBACKUP_CLOUD_ACCESS_KEY_ID", "").strip() or str(
            self._data.get("cloud", {}).get("access_key_id", "") or ""
        ).strip()

    @property
    def cloud_secret_access_key(self) -> str:
        return self._get_secret("cloud_secret_access_key", "GHOSTBACKUP_CLOUD_SECRET_ACCESS_KEY").strip()

    # ── Central console agent ────────────────────────────────────────────────

    @property
    def console_enabled(self) -> bool:
        return bool(self._data.get("console", {}).get("enabled", False))

    @property
    def console_url(self) -> str:
        return str(self._data.get("console", {}).get("url", "") or "").strip()

    @property
    def console_agent_name(self) -> str:
        return str(self._data.get("console", {}).get("agent_name", "") or "").strip()

    @property
    def console_allow_http(self) -> bool:
        return bool(self._data.get("console", {}).get("allow_http", False))

    @property
    def console_interval_seconds(self) -> int:
        value = self._data.get("console", {}).get("interval_seconds", 60)
        if isinstance(value, bool) or not isinstance(value, int):
            return 60
        return max(15, min(3600, value))

    @property
    def console_agent_token(self) -> str:
        return self._get_secret("console_agent_token", "GHOSTBACKUP_CONSOLE_AGENT_TOKEN").strip()

    @property
    def cloud_path_style(self) -> bool:
        return bool(self._data.get("cloud", {}).get("path_style", True))

    @property
    def cloud_allow_http(self) -> bool:
        return bool(self._data.get("cloud", {}).get("allow_http", False))

    @property
    def cloud_sync_after_backup(self) -> bool:
        return bool(self._data.get("cloud", {}).get("sync_after_backup", True))

    @property
    def cloud_lock_days(self) -> int:
        value = self._data.get("cloud", {}).get("lock_days", 30)
        if isinstance(value, bool) or not isinstance(value, int):
            return 30
        return max(0, min(3650, value))

    # ── Security / ransomware guard ───────────────────────────────────────────

    @property
    def ransomware_guard_enabled(self) -> bool:
        return bool(self._data.get("security", {}).get("ransomware_guard", True))

    @property
    def mass_change_guard_enabled(self) -> bool:
        return bool(self._data.get("security", {}).get("mass_change_guard", True))

    @property
    def ransom_extensions_enabled(self) -> bool:
        return bool(self._data.get("security", {}).get("ransom_extensions", True))

    @property
    def canary_files_enabled(self) -> bool:
        return bool(self._data.get("security", {}).get("canary_files", True))

    @property
    def mass_change_percent(self) -> int:
        value = self._data.get("security", {}).get("mass_change_percent", 30)
        if isinstance(value, bool) or not isinstance(value, int):
            return 30
        return max(1, min(100, value))

    @property
    def mass_change_min_files(self) -> int:
        value = self._data.get("security", {}).get("mass_change_min_files", 25)
        if isinstance(value, bool) or not isinstance(value, int):
            return 25
        return max(1, min(100000, value))

    # ── Offline removable drive copy ──────────────────────────────────────────

    @property
    def offline_enabled(self) -> bool:
        return bool(self._data.get("offline", {}).get("enabled", False))

    @property
    def offline_path(self) -> str:
        return str(self._data.get("offline", {}).get("path", "") or "").strip()

    @property
    def offline_auto_eject(self) -> bool:
        return bool(self._data.get("offline", {}).get("auto_eject", True))

    # ── Sources ───────────────────────────────────────────────────────────────

    @property
    def sources(self) -> list[SourceConfig]:
        return [SourceConfig(**s) for s in self._data.get("sources", [])]

    def get_enabled_sources(self) -> list[dict]:
        return [s for s in self._data.get("sources", []) if s.get("enabled", True)]

    def add_site(self, source: dict) -> dict:
        label, path = _validate_source(
            source.get("label") or source.get("name"), source.get("path"))
        existing = [s.get("label") or s.get("name") for s in self._data["sources"]]
        if label in existing:
            raise ValueError(f"Source '{label}' already exists")
        enabled = source.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("Source enabled must be true or false")
        created = {
            "label":   label,
            "path":    path,
            "enabled": enabled,
        }
        self._data["sources"].append(created)
        self._save()
        if self._manifest_ref:
            self._manifest_ref.log_config_change("sources.add", None, created)
        return created

    def remove_site(self, name: str) -> bool:
        for idx, source in enumerate(self._data["sources"]):
            source_name = source.get("label") or source.get("name")
            if source_name != name:
                continue

            removed = deepcopy(source)
            del self._data["sources"][idx]
            self._save()
            if self._manifest_ref:
                self._manifest_ref.log_config_change("sources.remove", removed, None)
            return True
        return False

    def update_site(self, name: str, updates: dict) -> dict:
        for source in self._data["sources"]:
            source_name = source.get("label") or source.get("name")
            if source_name != name:
                continue

            old = deepcopy(source)
            if "enabled" in updates:
                if not isinstance(updates["enabled"], bool):
                    raise ValueError("Source enabled must be true or false")
                source["enabled"] = updates["enabled"]

            self._save()
            if self._manifest_ref and old != source:
                self._manifest_ref.log_config_change("sources.update", old, source)
            return source
        raise ValueError(f"Source '{name}' not found")

    # ── Schedule ──────────────────────────────────────────────────────────────

    @property
    def schedule_time(self) -> str:
        return self._data["schedule"]["time"]

    @property
    def timezone(self) -> str:
        return self._data["schedule"]["timezone"]

    @property
    def max_job_minutes(self) -> int:
        return self._data["schedule"]["max_job_minutes"]

    @property
    def retry_count(self) -> int:
        return self._data["schedule"]["retry_count"]

    @property
    def retry_delay_minutes(self) -> int:
        return self._data["schedule"]["retry_delay_minutes"]

    # ── Performance ───────────────────────────────────────────────────────────

    @property
    def concurrency(self) -> int:
        return self._data["performance"]["concurrency"]

    @property
    def max_file_size_bytes(self) -> int:
        return self._data["performance"]["max_file_size_gb"] * 1024 ** 3

    @property
    def chunk_size_bytes(self) -> int:
        return self._data["performance"]["chunk_size_mb"] * 1024 * 1024

    # ── Backup ────────────────────────────────────────────────────────────────

    @property
    def verify_checksums(self) -> bool:
        return self._data["backup"].get("verify_checksums", True)

    @property
    def vss_enabled(self) -> bool:
        return bool(self._data.get("backup", {}).get("vss_enabled", True))

    @property
    def dedup_enabled(self) -> bool:
        return bool(self._data.get("backup", {}).get("dedup_enabled", True))

    @property
    def compression_level(self) -> int:
        value = self._data.get("backup", {}).get("compression_level", 3)
        if isinstance(value, bool) or not isinstance(value, int):
            return 3
        return max(0, min(22, value))

    @property
    def version_count(self) -> int:
        return self._data["backup"]["version_count"]

    @property
    def exclude_patterns(self) -> list[str]:
        return self._data["backup"]["exclude_patterns"]

    @property
    def circuit_breaker_threshold(self) -> float:
        return self._data.get("circuit_breaker_threshold", 0.05)

    # ── Watcher ───────────────────────────────────────────────────────────────

    @property
    def watcher_enabled(self) -> bool:
        return bool(self._data.get("watcher", {}).get("enabled", True))

    @property
    def watcher_debounce_seconds(self) -> int:
        return self._data["watcher"]["debounce_seconds"]

    @property
    def watcher_cooldown_seconds(self) -> int:
        return self._data["watcher"]["cooldown_seconds"]

    # ── Restore drill ─────────────────────────────────────────────────────────

    @property
    def restore_drill_enabled(self) -> bool:
        return bool(self._data.get("restore_drill", {}).get("enabled", True))

    @property
    def restore_drill_interval_days(self) -> int:
        value = self._data.get("restore_drill", {}).get("interval_days", 30)
        if isinstance(value, bool) or not isinstance(value, int):
            return 30
        return max(1, min(365, value))

    @property
    def restore_drill_files_count(self) -> int:
        value = self._data.get("restore_drill", {}).get("files_count", 3)
        if isinstance(value, bool) or not isinstance(value, int):
            return 3
        return max(1, min(50, value))

    @property
    def restore_drill_email_report(self) -> bool:
        return bool(self._data.get("restore_drill", {}).get("email_report", True))

    # ── Retention ─────────────────────────────────────────────────────────────

    @property
    def retention_daily_days(self) -> int:
        return self._data["retention"]["daily_days"]

    @property
    def retention_all_versions_days(self) -> int:
        value = self._data.get("retention", {}).get("all_versions_days", 30)
        if isinstance(value, bool) or not isinstance(value, int):
            return 30
        return max(1, value)

    @property
    def retention_weekly_days(self) -> int:
        return self._data["retention"]["weekly_days"]

    @property
    def retention_guard_days(self) -> int:
        return max(7, self._data["retention"]["guard_days"])

    @property
    def immutable_days(self) -> int:
        return self._data.get("retention", {}).get("immutable_days", 7)

    @property
    def retention_auto_prune(self) -> bool:
        return bool(self._data.get("retention", {}).get("auto_prune", True))

    @property
    def compliance_years(self) -> int:
        return self._data["retention"].get("compliance_years", 7)

    @property
    def compliance_min_days(self) -> int:
        return self.compliance_years * 365

    # ── SMTP ──────────────────────────────────────────────────────────────────

    @property
    def smtp_host(self) -> str:
        return self._data["smtp"]["host"]

    @property
    def smtp_port(self) -> int:
        return self._data["smtp"]["port"]

    @property
    def smtp_use_tls(self) -> bool:
        return self._data["smtp"]["use_tls"]

    @property
    def smtp_user(self) -> str:
        return self._data["smtp"].get("user", "")

    @property
    def smtp_recipients(self) -> list[str]:
        return self._data["smtp"]["recipients"]

    # ── Updates ───────────────────────────────────────────────────────────────

    def reset_to_defaults(self) -> None:
        """Reset all configuration to factory defaults and persist to disk."""
        self._data = deepcopy(DEFAULTS)
        self._save()
        logger.info("Configuration reset to factory defaults")

    def _validate_update(self, updates: dict) -> None:
        """Raise ValueError if any value in a flat update dict is out of range or invalid."""
        for path_key in ("ssd_path", "secondary_ssd_path"):
            if path_key in updates:
                v = updates[path_key]
                if not isinstance(v, str):
                    raise ValueError(f"{path_key} must be a string")
                if v and ("\x00" in v or v.startswith("http://") or v.startswith("https://")):
                    raise ValueError(f"{path_key} must be a local folder or SMB share path, not a URL")
                if is_unc_path(v):
                    if not _supports_smb():
                        raise ValueError(f"{path_key}: SMB network shares are supported on Windows and macOS only")
                    try:
                        updates[path_key] = validate_unc_path(v)
                    except ValueError as exc:
                        raise ValueError(f"{path_key}: {exc}") from exc
        for user_key in ("smb_primary_username", "smb_secondary_username"):
            if user_key in updates:
                v = updates[user_key]
                if not isinstance(v, str):
                    raise ValueError(f"{user_key} must be a string")
                v = v.strip()
                if len(v) > 256 or "\x00" in v or any(ord(ch) < 32 or ord(ch) == 127 for ch in v):
                    raise ValueError(f"{user_key} is invalid")
                updates[user_key] = v
        new_ssd_path = updates.get("ssd_path", self._data.get("ssd_path", ""))
        new_secondary_path = updates.get("secondary_ssd_path", self._data.get("secondary_ssd_path", ""))
        if (is_unc_path(str(new_ssd_path)) or is_unc_path(str(new_secondary_path))) and not self.encryption_config_enabled:
            raise ValueError("Encryption must be enabled before using an SMB network share target")
        if "schedule_time" in updates:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(updates["schedule_time"])):
                raise ValueError("schedule_time must be HH:MM (00:00–23:59)")
        if "timezone" in updates:
            if updates["timezone"] not in available_timezones():
                raise ValueError(f"Unknown timezone: {updates['timezone']}")
        if "concurrency" in updates:
            v = updates["concurrency"]
            if not isinstance(v, int) or not (1 <= v <= 32):
                raise ValueError("concurrency must be an integer between 1 and 32")
        if "max_file_size_gb" in updates:
            v = updates["max_file_size_gb"]
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise ValueError("max_file_size_gb must be a non-negative integer (0 = no limit)")
        if "circuit_breaker_threshold" in updates:
            v = updates["circuit_breaker_threshold"]
            if not isinstance(v, (int, float)) or not (0.0 <= v <= 1.0):
                raise ValueError("circuit_breaker_threshold must be a float between 0.0 and 1.0")
        if "immutable_days" in updates:
            v = updates["immutable_days"]
            if not isinstance(v, int) or v < 7:
                raise ValueError("immutable_days must be an integer >= 7")
        if "compression_level" in updates:
            v = updates["compression_level"]
            if isinstance(v, bool) or not isinstance(v, int) or not (0 <= v <= 22):
                raise ValueError("compression_level must be an integer between 0 and 22")
        if "exclude_patterns" in updates:
            if not isinstance(updates["exclude_patterns"], list) or not all(
                isinstance(p, str) for p in updates["exclude_patterns"]
            ):
                raise ValueError("exclude_patterns must be a list of strings")
        for bool_key in ("cloud_enabled", "cloud_path_style", "cloud_allow_http", "cloud_sync_after_backup", "watcher_enabled"):
            if bool_key in updates and not isinstance(updates[bool_key], bool):
                raise ValueError(f"{bool_key} must be true or false")
        for text_key in ("cloud_endpoint", "cloud_region", "cloud_bucket", "cloud_prefix", "cloud_access_key_id"):
            if text_key in updates and not isinstance(updates[text_key], str):
                raise ValueError(f"{text_key} must be a string")
        if "cloud_endpoint" in updates:
            endpoint = updates["cloud_endpoint"].strip()
            if endpoint and not re.match(r"^https?://", endpoint, re.IGNORECASE):
                raise ValueError("cloud_endpoint must start with https:// or http://")
            allow_http = updates.get("cloud_allow_http", self._data.get("cloud", {}).get("allow_http", False))
            if endpoint.lower().startswith("http://") and allow_http is not True:
                raise ValueError("cloud_endpoint with http:// requires allow_http for local tests")
        if "cloud_prefix" in updates:
            raw_prefix = updates["cloud_prefix"].strip("/")
            if raw_prefix and (
                "\\" in raw_prefix or "\x00" in raw_prefix
                or any(part in ("", ".", "..") for part in raw_prefix.split("/"))
            ):
                raise ValueError("cloud_prefix contains invalid path segments")
        if "cloud_bucket" in updates and any(ch.isspace() or ch in "/\\\x00" for ch in updates["cloud_bucket"]):
            raise ValueError("cloud_bucket contains invalid characters")
        if "cloud_lock_days" in updates:
            v = updates["cloud_lock_days"]
            if isinstance(v, bool) or not isinstance(v, int) or not (0 <= v <= 3650):
                raise ValueError("cloud_lock_days must be an integer between 0 and 3650")
        for bool_key in ("console_enabled", "console_allow_http"):
            if bool_key in updates and not isinstance(updates[bool_key], bool):
                raise ValueError(f"{bool_key} must be true or false")
        for text_key in ("console_url", "console_agent_name"):
            if text_key in updates and not isinstance(updates[text_key], str):
                raise ValueError(f"{text_key} must be a string")
        if "console_agent_name" in updates and len(updates["console_agent_name"].strip()) > 80:
            raise ValueError("console_agent_name must be 80 characters or fewer")
        if "console_url" in updates:
            console_url = updates["console_url"].strip().rstrip("/")
            if console_url:
                if not re.match(r"^https?://", console_url, re.IGNORECASE):
                    raise ValueError("console_url must start with https:// or http://")
                allow_http = updates.get(
                    "console_allow_http",
                    self._data.get("console", {}).get("allow_http", False),
                )
                if console_url.lower().startswith("http://") and allow_http is not True:
                    raise ValueError("console_url with http:// requires allow_http for local tests")
            updates["console_url"] = console_url
        if "console_interval_seconds" in updates:
            v = updates["console_interval_seconds"]
            if isinstance(v, bool) or not isinstance(v, int) or not (15 <= v <= 3600):
                raise ValueError("console_interval_seconds must be an integer between 15 and 3600")
        for bool_key in (
            "ransomware_guard", "mass_change_guard", "ransom_extensions",
            "canary_files", "offline_enabled", "offline_auto_eject",
        ):
            if bool_key in updates and not isinstance(updates[bool_key], bool):
                raise ValueError(f"{bool_key} must be true or false")
        if "mass_change_percent" in updates:
            v = updates["mass_change_percent"]
            if isinstance(v, bool) or not isinstance(v, int) or not (1 <= v <= 100):
                raise ValueError("mass_change_percent must be an integer between 1 and 100")
        if "mass_change_min_files" in updates:
            v = updates["mass_change_min_files"]
            if isinstance(v, bool) or not isinstance(v, int) or not (1 <= v <= 100000):
                raise ValueError("mass_change_min_files must be an integer between 1 and 100000")
        if "offline_path" in updates:
            v = updates["offline_path"]
            if not isinstance(v, str):
                raise ValueError("offline_path must be a string")
            if v and ("\x00" in v or v.startswith(("http://", "https://"))):
                raise ValueError("offline_path must be a local folder path, not a URL")
            if v.strip() and not Path(v.strip()).is_absolute():
                raise ValueError("offline_path must be an absolute folder path")
        new_offline_enabled = updates.get(
            "offline_enabled", self._data.get("offline", {}).get("enabled", False)
        )
        new_offline_path = updates.get(
            "offline_path", self._data.get("offline", {}).get("path", "")
        )
        if new_offline_enabled is True and not str(new_offline_path or "").strip():
            raise ValueError("offline_path is required when offline copy is enabled")
        for bool_key in ("drill_enabled", "drill_email_report"):
            if bool_key in updates and not isinstance(updates[bool_key], bool):
                raise ValueError(f"{bool_key} must be true or false")
        if "drill_interval_days" in updates:
            v = updates["drill_interval_days"]
            if isinstance(v, bool) or not isinstance(v, int) or not (1 <= v <= 365):
                raise ValueError("drill_interval_days must be an integer between 1 and 365")
        if "drill_files_count" in updates:
            v = updates["drill_files_count"]
            if isinstance(v, bool) or not isinstance(v, int) or not (1 <= v <= 50):
                raise ValueError("drill_files_count must be an integer between 1 and 50")

    def update(self, updates: dict) -> List[str]:
        """
        Apply a flat update dict and log each changed field to the audit trail.
        Unknown keys are silently ignored.
        """
        self._validate_update(updates)
        mapping = {
            "ssd_path":                  ("ssd_path",),
            "secondary_ssd_path":        ("secondary_ssd_path",),
            "smb_primary_username":      ("smb_primary_username",),
            "smb_secondary_username":    ("smb_secondary_username",),
            "schedule_time":             ("schedule",    "time"),
            "timezone":                  ("schedule",    "timezone"),
            "concurrency":               ("performance", "concurrency"),
            "max_file_size_gb":          ("performance", "max_file_size_gb"),
            "verify_checksums":          ("backup",      "verify_checksums"),
            "vss_enabled":               ("backup",      "vss_enabled"),
            "dedup_enabled":             ("backup",      "dedup_enabled"),
            "compression_level":         ("backup",      "compression_level"),
            # version_count is stored in config but not yet enforced by the pruner.
            # It is intentionally excluded here so the API cannot write a value
            # that would silently have no effect.
            "exclude_patterns":          ("backup",      "exclude_patterns"),
            "watcher_enabled":           ("watcher",     "enabled"),
            "circuit_breaker_threshold": ("circuit_breaker_threshold",),
            "immutable_days":            ("retention",   "immutable_days"),
            "cloud_enabled":             ("cloud",       "enabled"),
            "cloud_endpoint":            ("cloud",       "endpoint"),
            "cloud_region":              ("cloud",       "region"),
            "cloud_bucket":              ("cloud",       "bucket"),
            "cloud_prefix":              ("cloud",       "prefix"),
            "cloud_access_key_id":       ("cloud",       "access_key_id"),
            "cloud_path_style":          ("cloud",       "path_style"),
            "cloud_allow_http":          ("cloud",       "allow_http"),
            "cloud_sync_after_backup":   ("cloud",       "sync_after_backup"),
            "cloud_lock_days":           ("cloud",       "lock_days"),
            "ransomware_guard":          ("security",    "ransomware_guard"),
            "mass_change_guard":         ("security",    "mass_change_guard"),
            "ransom_extensions":         ("security",    "ransom_extensions"),
            "canary_files":              ("security",    "canary_files"),
            "mass_change_percent":       ("security",    "mass_change_percent"),
            "mass_change_min_files":     ("security",    "mass_change_min_files"),
            "offline_enabled":           ("offline",     "enabled"),
            "offline_path":              ("offline",     "path"),
            "offline_auto_eject":        ("offline",     "auto_eject"),
            "console_enabled":           ("console",     "enabled"),
            "console_url":               ("console",     "url"),
            "console_agent_name":        ("console",     "agent_name"),
            "console_allow_http":        ("console",     "allow_http"),
            "console_interval_seconds":  ("console",     "interval_seconds"),
            "drill_enabled":             ("restore_drill", "enabled"),
            "drill_interval_days":       ("restore_drill", "interval_days"),
            "drill_files_count":         ("restore_drill", "files_count"),
            "drill_email_report":        ("restore_drill", "email_report"),
        }
        ignored = []
        for key, val in updates.items():
            if key not in mapping:
                ignored.append(key)
                continue
            path = mapping[key]
            if len(path) == 1:
                old_val = self._data.get(path[0])
                self._data[path[0]] = val
            else:
                old_val = self._data.get(path[0], {}).get(path[1])
                self._data[path[0]][path[1]] = val
            if self._manifest_ref and old_val != val:
                self._manifest_ref.log_config_change(key, old_val, val)
        self._save()
        logger.info(f"Config updated: {list(updates.keys())}")
        return ignored

    def validate_update(self, updates: dict) -> None:
        """Validate a flat config update without applying it."""
        self._validate_update(updates)

    def update_smtp(self, smtp: dict) -> None:
        SMTP_KEYS = {"host", "port", "sender", "recipients", "use_tls", "username", "user"}
        smtp_safe = {k: v for k, v in smtp.items() if k in SMTP_KEYS}
        if isinstance(smtp_safe.get("host"), str):
            smtp_safe["host"] = smtp_safe["host"].strip()
        if isinstance(smtp_safe.get("user"), str):
            smtp_safe["user"] = smtp_safe["user"].strip()
        if isinstance(smtp_safe.get("recipients"), list):
            smtp_safe["recipients"] = [
                r.strip() if isinstance(r, str) else r for r in smtp_safe["recipients"]
            ]
        candidate = deepcopy(self._data.get("smtp"))
        if not isinstance(candidate, dict):
            candidate = deepcopy(DEFAULTS["smtp"])
        _deep_merge(candidate, smtp_safe)
        _validate_smtp_settings(candidate)
        self._data["smtp"] = candidate
        self._save()

    def update_retention(self, retention: dict) -> None:
        """
        Update retention settings, enforcing the compliance minimum (UK Companies Act 2006).
        Raises ValueError if the new values violate compliance or logical constraints.
        """
        new_guard  = retention.get("guard_days",  self.retention_guard_days)
        new_daily  = retention.get("daily_days",  self.retention_daily_days)
        new_versions = retention.get("all_versions_days", self.retention_all_versions_days)
        new_weekly = retention.get("weekly_days", self.retention_weekly_days)
        new_auto   = retention.get("auto_prune")
        if new_auto is None:
            new_auto = self.retention_auto_prune

        if new_guard < 7:
            raise ValueError("guard_days cannot be less than 7")
        if new_versions < 1 or new_versions > new_daily:
            raise ValueError("all_versions_days must be between 1 and daily_days")
        if new_weekly < self.compliance_min_days:
            raise ValueError(
                f"weekly_days ({new_weekly}) cannot be less than the compliance minimum "
                f"of {self.compliance_min_days} days ({self.compliance_years} years, "
                f"UK Companies Act 2006). Update compliance_years in config.yaml to change this."
            )
        if new_daily > new_weekly:
            raise ValueError("daily_days cannot exceed weekly_days")

        old = {
            "daily_days":  self.retention_daily_days,
            "all_versions_days": self.retention_all_versions_days,
            "weekly_days": self.retention_weekly_days,
            "guard_days":  self.retention_guard_days,
            "auto_prune":  self.retention_auto_prune,
        }
        _deep_merge(self._data["retention"], {
            "daily_days":  new_daily,
            "all_versions_days": new_versions,
            "weekly_days": new_weekly,
            "guard_days":  new_guard,
            "auto_prune":  bool(new_auto),
        })
        self._save()
        if self._manifest_ref:
            self._manifest_ref.log_config_change("retention", old, self._data["retention"])

    # ── Safe export ───────────────────────────────────────────────────────────

    def to_dict_safe(self) -> dict:
        """Return config dict safe for API responses — no secrets, computed fields added."""
        safe = deepcopy(self._data)
        safe.pop("_secrets", None)
        if "smtp" in safe:
            safe["smtp"].pop("password", None)
        safe["encryption_active"]   = self.encryption_enabled
        safe["hkdf_salt_active"]     = bool(self.hkdf_salt != b"ghostbackup-stream-v1")
        safe["compliance_min_days"] = self.compliance_min_days
        safe["has_smb_primary_password"] = bool(self.smb_primary_password)
        safe["has_smb_secondary_password"] = bool(self.smb_secondary_password)
        return safe

    # ── Logging ───────────────────────────────────────────────────────────────

    @property
    def log_level(self) -> str:
        return self._data["logging"]["level"]

    @property
    def log_retention_days(self) -> int:
        return self._data["logging"]["retention_days"]

    @property
    def log_dir(self) -> Path:
        return Path(self._data["logging"]["log_dir"])


# ── Module-level utilities ────────────────────────────────────────────────────

def _deep_merge(base: dict, override: dict) -> None:
    """Recursively merge override into base in place."""
    for k, v in override.items():
        if k in base and isinstance(base[k], dict) and isinstance(v, dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
