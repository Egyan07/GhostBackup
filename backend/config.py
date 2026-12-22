"""
config.py — GhostBackup Configuration Manager

Loads configuration from a YAML file, provides typed property access,
and enforces compliance constraints. Secrets (SMTP password, encryption key)
are read exclusively from environment variables and never persisted to disk.
"""

import logging
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, List, Optional
from zoneinfo import available_timezones

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, Field

logger = logging.getLogger("config")

_keyring: Any = None
try:
    import keyring as _keyring  # type: ignore[import-untyped]
    logger.info("Keyring available — secrets can use Windows Credential Manager")
except ImportError:
    logger.info("Keyring not installed — using environment variables for secrets")

CONFIG_PATH = Path(os.getenv("GHOSTBACKUP_CONFIG", "config/config.yaml"))
CANARY_FILENAME = ".ghostbackup-canary"

DEFAULTS: dict = {
    "ssd_path":           "",
    "secondary_ssd_path": "",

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
            with open(self._path, "r", encoding="utf-8") as f:
                user_cfg = yaml.safe_load(f) or {}
            _deep_merge(self._data, user_cfg)
        else:
            logger.warning(f"Config not found at {self._path} — using defaults")
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._save()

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
        label = source.get("label") or source.get("name", "")
        path  = source.get("path", "")
        if not label:
            raise ValueError("Source requires a label")
        if not path:
            raise ValueError("Source requires a path")
        existing = [s.get("label") or s.get("name") for s in self._data["sources"]]
        if label in existing:
            raise ValueError(f"Source '{label}' already exists")
        created = {
            "label":   label,
            "path":    path,
            "enabled": source.get("enabled", True),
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
                source["enabled"] = bool(updates["enabled"])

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
                    raise ValueError(f"{path_key} must be a local filesystem path, not a URL")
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
            if not isinstance(v, int) or not (1 <= v <= 100):
                raise ValueError("max_file_size_gb must be an integer between 1 and 100")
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

    def update(self, updates: dict) -> List[str]:
        """
        Apply a flat update dict and log each changed field to the audit trail.
        Unknown keys are silently ignored.
        """
        self._validate_update(updates)
        mapping = {
            "ssd_path":                  ("ssd_path",),
            "secondary_ssd_path":        ("secondary_ssd_path",),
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

    def update_smtp(self, smtp: dict) -> None:
        SMTP_KEYS = {"host", "port", "sender", "recipients", "use_tls", "username", "user"}
        smtp_safe = {k: v for k, v in smtp.items() if k in SMTP_KEYS}
        _deep_merge(self._data["smtp"], smtp_safe)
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
        safe["compliance_min_days"] = self.compliance_min_days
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
