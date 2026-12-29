import { useState, useEffect } from "react";
import api from "../api-client";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type {
  BackupConfig as BackupConfigType,
  CloudStatus,
  SsdStorage,
  VssStatus,
} from "../types";

function SsdDriveStatus({
  path,
  refreshKey,
  target = "primary",
  optional = false,
}: {
  path?: string;
  refreshKey?: number;
  target?: "primary" | "secondary";
  optional?: boolean;
}) {
  const [status, setStatus] = useState<SsdStorage | null>(null);

  useEffect(() => {
    if (!path) {
      setStatus(null);
      return;
    }
    api
      .ssdStatus(target)
      .then(setStatus)
      .catch(() => setStatus(null));
  }, [path, refreshKey, target]);

  if (!path && optional) return null;

  if (!path)
    return (
      <div className="alert alert-warn">
        <span className="alert-icon" aria-label="Warning" role="img">
          <Icon name="alert" size={15} />
        </span>
        <span>No SSD destination configured. Set a path above and save.</span>
      </div>
    );

  if (!status) return null;

  const pct = status.total_gb > 0 ? (status.used_gb / status.total_gb) * 100 : 0;
  const free = status.available_gb?.toFixed(1) ?? "—";
  const isOk = status.status === "ok";
  const tone = pct > 85 ? "bad" : pct > 65 ? "warn" : "";

  return (
    <div className="drive">
      <span className={`drive-icon ${isOk ? "" : "is-bad"}`}>
        <Icon name={isOk ? "drive" : "alert"} size={18} />
      </span>
      <div className="drive-body">
        <div className="drive-head">
          <span className={`drive-state ${isOk ? "" : "is-bad"}`}>
            {isOk ? "SSD connected" : "SSD unavailable"}
          </span>
          <span className="drive-path mono">{path}</span>
          {isOk && <span className="drive-pct mono">{pct.toFixed(0)}% used</span>}
        </div>
        {isOk ? (
          <>
            <div className="capacity-bar drive-bar">
              <div
                className={`capacity-fill ${tone}`}
                style={{ width: `${Math.min(pct, 100)}%` }}
              />
            </div>
            <div className="drive-meta mono">
              {status.used_gb?.toFixed(1)} GB used · {free} GB free · {status.total_gb?.toFixed(0)}{" "}
              GB total
            </div>
          </>
        ) : (
          <div className="text-xs text-red">
            {status.error || "Drive not found or inaccessible"}
          </div>
        )}
      </div>
    </div>
  );
}

export default function BackupConfig() {
  const [cfg, setCfg] = useState<BackupConfigType | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [ssdRefresh, setSsdRefresh] = useState(0);
  const [smbPrimaryPassword, setSmbPrimaryPassword] = useState("");
  const [smbSecondaryPassword, setSmbSecondaryPassword] = useState("");
  const [targetBusy, setTargetBusy] = useState<"primary" | "secondary" | null>(null);
  const [targetMessage, setTargetMessage] = useState<string | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [vss, setVss] = useState<VssStatus | null>(null);
  const [cloud, setCloud] = useState<CloudStatus | null>(null);
  const [cloudSecret, setCloudSecret] = useState("");
  const [cloudSaving, setCloudSaving] = useState(false);
  const [cloudBusy, setCloudBusy] = useState(false);
  const [cloudMessage, setCloudMessage] = useState<string | null>(null);
  const [newEx, setNewEx] = useState("");
  const [addingFolder, setAddingFolder] = useState(false);
  const [newFolder, setNewFolder] = useState({ label: "", path: "", enabled: true });

  useEffect(() => {
    api
      .getConfig()
      .then((d) => {
        setCfg(d);
        setLoading(false);
      })
      .catch((e) => {
        setError(e as Error);
        setLoading(false);
      });
    api
      .vssStatus?.()
      .then(setVss)
      .catch(() => setVss(null));
    api
      .cloudStatus?.()
      .then(setCloud)
      .catch(() => setCloud(null));
  }, []);

  useEffect(() => {
    if (!cloud?.syncing) return;
    const id = setInterval(() => {
      api
        .cloudStatus?.()
        .then((s) => {
          if (s) setCloud(s);
        })
        .catch(() => undefined);
    }, 1500);
    return () => clearInterval(id);
  }, [cloud?.syncing]);

  if (loading) return <LoadingState />;
  if (!cfg) return <ErrBanner error={error} />;

  const buildPayload = (c: BackupConfigType) => ({
    ssd_path: c.ssd_path,
    secondary_ssd_path: c.secondary_ssd_path || "",
    smb_primary_username: c.smb_primary_username || "",
    smb_secondary_username: c.smb_secondary_username || "",
    ...(smbPrimaryPassword.trim() ? { smb_primary_password: smbPrimaryPassword.trim() } : {}),
    ...(smbSecondaryPassword.trim() ? { smb_secondary_password: smbSecondaryPassword.trim() } : {}),
    schedule_time: c.schedule?.time,
    timezone: c.schedule?.timezone,
    concurrency: c.performance?.concurrency,
    max_file_size_gb: c.performance?.max_file_size_gb,
    verify_checksums: c.backup?.verify_checksums,
    vss_enabled: c.backup?.vss_enabled,
    dedup_enabled: c.backup?.dedup_enabled,
    exclude_patterns: c.backup?.exclude_patterns,
  });

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.updateConfig(buildPayload(cfg));
      setCfg((c) =>
        c
          ? {
              ...c,
              has_smb_primary_password:
                c.has_smb_primary_password || Boolean(smbPrimaryPassword.trim()),
              has_smb_secondary_password:
                c.has_smb_secondary_password || Boolean(smbSecondaryPassword.trim()),
            }
          : c
      );
      setSmbPrimaryPassword("");
      setSmbSecondaryPassword("");
      setSsdRefresh((n) => n + 1);
      setSaved(true);
      setTimeout(() => setSaved(false), 2500);
    } catch (e) {
      setError(e as Error);
    } finally {
      setSaving(false);
    }
  };

  const testTarget = async (target: "primary" | "secondary") => {
    setTargetBusy(target);
    setError(null);
    setTargetMessage(null);
    try {
      await api.updateConfig(buildPayload(cfg));
      setCfg((c) =>
        c
          ? {
              ...c,
              has_smb_primary_password:
                c.has_smb_primary_password || Boolean(smbPrimaryPassword.trim()),
              has_smb_secondary_password:
                c.has_smb_secondary_password || Boolean(smbSecondaryPassword.trim()),
            }
          : c
      );
      setSmbPrimaryPassword("");
      setSmbSecondaryPassword("");
      setSsdRefresh((n) => n + 1);
      if (!api.testSsd) throw new Error("Target connection test is not available");
      const res = await api.testSsd(target);
      setTargetMessage(
        `${target === "primary" ? "Primary" : "Secondary"}: ${res.message || "Connection OK"}`
      );
    } catch (e) {
      setError(e as Error);
    } finally {
      setTargetBusy(null);
    }
  };

  const cloudPayload = () => {
    const c = cfg.cloud || {};
    return {
      enabled: c.enabled ?? false,
      endpoint: c.endpoint || "",
      region: c.region || "auto",
      bucket: c.bucket || "",
      prefix: c.prefix || "ghostbackup",
      access_key_id: c.access_key_id || "",
      path_style: c.path_style ?? true,
      allow_http: c.allow_http ?? false,
      sync_after_backup: c.sync_after_backup ?? true,
      lock_days: c.lock_days ?? 30,
      ...(cloudSecret.trim() ? { secret_access_key: cloudSecret.trim() } : {}),
    };
  };

  const saveCloud = async (showMessage = true) => {
    setCloudSaving(true);
    setError(null);
    setCloudMessage(null);
    try {
      if (!api.updateCloud) throw new Error("Cloud settings are not available");
      const res = await api.updateCloud(cloudPayload());
      setCloud(res.cloud);
      setCloudSecret("");
      if (showMessage) setCloudMessage(res.message || "Cloud settings saved");
      return true;
    } catch (e) {
      setError(e as Error);
      return false;
    } finally {
      setCloudSaving(false);
    }
  };

  const testCloudConnection = async () => {
    setCloudBusy(true);
    setError(null);
    setCloudMessage(null);
    try {
      if (!api.updateCloud || !api.testCloud) {
        throw new Error("Cloud settings are not available");
      }
      const saved = await api.updateCloud(cloudPayload());
      setCloud(saved.cloud);
      setCloudSecret("");
      const res = await api.testCloud();
      setCloudMessage(res.message || "Cloud connection OK");
    } catch (e) {
      setError(e as Error);
    } finally {
      setCloudBusy(false);
    }
  };

  const syncCloudNow = async () => {
    setCloudBusy(true);
    setError(null);
    setCloudMessage(null);
    try {
      if (!api.updateCloud || !api.syncCloud) {
        throw new Error("Cloud sync is not available");
      }
      const saved = await api.updateCloud(cloudPayload());
      setCloud(saved.cloud);
      setCloudSecret("");
      const res = await api.syncCloud();
      setCloudMessage(res.message || "Cloud sync started");
      const status = await api.cloudStatus?.();
      if (status) setCloud(status);
    } catch (e) {
      setError(e as Error);
    } finally {
      setCloudBusy(false);
    }
  };

  const pickSsd = async () => {
    if (!window.ghostbackup?.openDirectory) return;
    const p = await window.ghostbackup.openDirectory();
    if (!p) return;
    const updated = { ...cfg, ssd_path: p };
    setCfg(updated);
    setSaving(true);
    setError(null);
    try {
      await api.updateConfig(buildPayload(updated));
      setSsdRefresh((n) => n + 1);
      setSaved(true);
      setTimeout(() => setSaved(false), 2500);
    } catch (e) {
      setError(e as Error);
    } finally {
      setSaving(false);
    }
  };

  const pickSecondary = async () => {
    if (!window.ghostbackup?.openDirectory) return;
    const p = await window.ghostbackup.openDirectory();
    if (!p) return;
    const updated = { ...cfg, secondary_ssd_path: p };
    setCfg(updated);
    setSaving(true);
    setError(null);
    try {
      await api.updateConfig(buildPayload(updated));
      setSsdRefresh((n) => n + 1);
      setSaved(true);
      setTimeout(() => setSaved(false), 2500);
    } catch (e) {
      setError(e as Error);
    } finally {
      setSaving(false);
    }
  };

  const pickFolderPath = async () => {
    if (!window.ghostbackup?.openDirectory) return;
    const p = await window.ghostbackup.openDirectory();
    if (p) setNewFolder((f) => ({ ...f, path: p, label: f.label || p.split(/[\\/]/).pop() || p }));
  };

  const addFolder = async () => {
    if (!newFolder.label || !newFolder.path) return;
    try {
      const { config } = await api.addSite(newFolder);
      setCfg(config);
      setNewFolder({ label: "", path: "", enabled: true });
      setAddingFolder(false);
    } catch (e) {
      setError(e as Error);
    }
  };

  const removeFolder = async (label: string) => {
    try {
      const { config } = await api.removeSite(label);
      setCfg(config);
    } catch (e) {
      setError(e as Error);
    }
  };

  const toggleFolder = async (label: string, enabled: boolean) => {
    setError(null);
    try {
      const { source } = await api.updateSite(label, { enabled });
      setCfg((c) =>
        c
          ? {
              ...c,
              sources: (c.sources || []).map((s) =>
                s.label === label || s.name === label ? source : s
              ),
            }
          : c
      );
    } catch (e) {
      setError(e as Error);
    }
  };

  const addEx = () => {
    if (!newEx.trim()) return;
    if ((cfg.backup?.exclude_patterns || []).includes(newEx.trim())) return;
    setCfg((c) =>
      c
        ? {
            ...c,
            backup: {
              ...c.backup,
              exclude_patterns: [...(c.backup?.exclude_patterns || []), newEx.trim()],
            },
          }
        : c
    );
    setNewEx("");
  };

  const remEx = (p: string) =>
    setCfg((c) =>
      c
        ? {
            ...c,
            backup: {
              ...c.backup,
              exclude_patterns: (c.backup?.exclude_patterns || []).filter((e) => e !== p),
            },
          }
        : c
    );

  const sources = cfg.sources || cfg.sites || [];
  const isUnc = (p?: string) => Boolean(p && (p.startsWith("\\\\") || p.startsWith("//")));
  const primarySmb =
    isUnc(cfg.ssd_path) ||
    Boolean(cfg.smb_primary_username) ||
    Boolean(cfg.has_smb_primary_password);
  const secondarySmb =
    isUnc(cfg.secondary_ssd_path) ||
    Boolean(cfg.smb_secondary_username) ||
    Boolean(cfg.has_smb_secondary_password);
  const networkTargetUsed = isUnc(cfg.ssd_path) || isUnc(cfg.secondary_ssd_path);
  const cloudEnabled = cfg.cloud?.enabled ?? false;
  const cloudSummary = (() => {
    if (!cloud) return "Cloud status is not available.";
    if (cloud.syncing) return "Syncing…";
    if (cloud.last_error) return `Last sync failed: ${cloud.last_error}`;
    if (cloud.last_sync) {
      const r = cloud.last_result;
      const when = cloud.last_sync.slice(0, 19).replace("T", " ");
      const locked = r?.locked_kept ? `, ${r.locked_kept} kept by lock` : "";
      const counts = r
        ? ` · ${r.uploaded_files} files, ${r.uploaded_chunks} chunks uploaded, ${r.deleted} removed${locked}`
        : "";
      return `Last synced ${when}${counts}`;
    }
    if (!cloud.enabled) return "Offsite sync is off.";
    if (!cloud.available) return "Not ready to sync.";
    return "Ready to sync.";
  })();

  return (
    <div>
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      <div className="card mb-16">
        <div className="card-head">
          <div className="card-title">Backup destination</div>
          <span className="text-xs text-tertiary">Local drive or SMB share</span>
        </div>
        <div className="flex gap-10 items-center mb-12" style={{ marginTop: 14 }}>
          <input
            className="fi flex-1"
            value={cfg.ssd_path || ""}
            onChange={(e) => setCfg((c) => (c ? { ...c, ssd_path: e.target.value } : c))}
            placeholder="e.g. D:\GhostBackup  or  \\server\share\GhostBackup"
          />
          <button className="btn btn-secondary btn-sm" onClick={pickSsd}>
            Browse…
          </button>
          <button className="btn btn-primary btn-sm" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
        <SsdDriveStatus path={cfg.ssd_path} refreshKey={ssdRefresh} />
        <label className="input-label mt-12">Secondary target (optional)</label>
        <div className="flex gap-10 items-center mb-12">
          <input
            className="fi flex-1"
            value={cfg.secondary_ssd_path || ""}
            onChange={(e) => setCfg((c) => (c ? { ...c, secondary_ssd_path: e.target.value } : c))}
            placeholder="e.g. E:\Backup2  or  \\server\share\Backup2"
          />
          <button className="btn btn-secondary btn-sm" onClick={pickSecondary}>
            Browse…
          </button>
        </div>
        {cfg.secondary_ssd_path && (
          <SsdDriveStatus
            path={cfg.secondary_ssd_path}
            refreshKey={ssdRefresh}
            target="secondary"
            optional
          />
        )}
        {networkTargetUsed && cfg.encryption_active === false && (
          <div className="text-xs text-red mt-12">
            Encryption must be enabled for an SMB network share target.
          </div>
        )}
        {(primarySmb || secondarySmb) && (
          <div className="mt-12">
            {primarySmb && (
              <div className="mb-10">
                <label className="input-label">Primary SMB login (optional)</label>
                <div className="flex gap-10 items-center">
                  <input
                    className="fi flex-1"
                    aria-label="Primary SMB username"
                    value={cfg.smb_primary_username || ""}
                    onChange={(e) =>
                      setCfg((c) => (c ? { ...c, smb_primary_username: e.target.value } : c))
                    }
                    placeholder="DOMAIN\user or user@domain"
                    autoComplete="off"
                  />
                  <input
                    className="fi flex-1"
                    aria-label="Primary SMB password"
                    type="password"
                    value={smbPrimaryPassword}
                    onChange={(e) => setSmbPrimaryPassword(e.target.value)}
                    placeholder={
                      cfg.has_smb_primary_password
                        ? "Saved in credential store (leave blank to keep)"
                        : "Share password"
                    }
                    autoComplete="new-password"
                  />
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    aria-label="Test primary target connection"
                    onClick={() => testTarget("primary")}
                    disabled={Boolean(targetBusy)}
                  >
                    {targetBusy === "primary" ? "Testing…" : "Test connection"}
                  </button>
                </div>
              </div>
            )}
            {secondarySmb && (
              <div className="mb-10">
                <label className="input-label">Secondary SMB login (optional)</label>
                <div className="flex gap-10 items-center">
                  <input
                    className="fi flex-1"
                    aria-label="Secondary SMB username"
                    value={cfg.smb_secondary_username || ""}
                    onChange={(e) =>
                      setCfg((c) => (c ? { ...c, smb_secondary_username: e.target.value } : c))
                    }
                    placeholder="DOMAIN\user or user@domain"
                    autoComplete="off"
                  />
                  <input
                    className="fi flex-1"
                    aria-label="Secondary SMB password"
                    type="password"
                    value={smbSecondaryPassword}
                    onChange={(e) => setSmbSecondaryPassword(e.target.value)}
                    placeholder={
                      cfg.has_smb_secondary_password
                        ? "Saved in credential store (leave blank to keep)"
                        : "Share password"
                    }
                    autoComplete="new-password"
                  />
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    aria-label="Test secondary target connection"
                    onClick={() => testTarget("secondary")}
                    disabled={Boolean(targetBusy)}
                  >
                    {targetBusy === "secondary" ? "Testing…" : "Test connection"}
                  </button>
                </div>
              </div>
            )}
            <div className="text-xs text-tertiary">
              Leave the login blank to use the current OS user or an existing mount. Passwords are
              stored in the system credential store (Credential Manager or Keychain). SMB targets
              need encryption enabled.
            </div>
            {targetMessage && (
              <div className="text-xs mt-8" role="status">
                {targetMessage}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="grid-2 mb-16">
        <div className="card">
          <div className="card-title">Schedule</div>
          <div className="fg">
            <label className="input-label">Daily backup time</label>
            <input
              className="fi"
              type="time"
              value={cfg.schedule?.time || "08:00"}
              onChange={(e) =>
                setCfg((c) => (c ? { ...c, schedule: { ...c.schedule, time: e.target.value } } : c))
              }
            />
          </div>
          <div className="fg">
            <label className="input-label">Timezone</label>
            <select
              className="fi"
              value={cfg.schedule?.timezone || "Europe/London"}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, schedule: { ...c.schedule, timezone: e.target.value } } : c
                )
              }
            >
              <option value="Europe/London">Europe/London (GMT/BST)</option>
              <option value="UTC">UTC</option>
              <option value="Europe/Dublin">Europe/Dublin (IST)</option>
              <option value="Europe/Paris">Europe/Paris (CET)</option>
              <option value="Europe/Berlin">Europe/Berlin (CET)</option>
              <option value="Europe/Amsterdam">Europe/Amsterdam (CET)</option>
              <option value="Europe/Zurich">Europe/Zurich (CET)</option>
              <option value="America/New_York">America/New_York (EST/EDT)</option>
              <option value="America/Chicago">America/Chicago (CST/CDT)</option>
              <option value="America/Los_Angeles">America/Los_Angeles (PST/PDT)</option>
              <option value="Asia/Kolkata">Asia/Kolkata (IST)</option>
              <option value="Asia/Kathmandu">Asia/Kathmandu (UTC+5:45)</option>
              <option value="Asia/Singapore">Asia/Singapore (SGT)</option>
              <option value="Australia/Sydney">Australia/Sydney (AEST)</option>
            </select>
          </div>
        </div>

        <div className="card">
          <div className="card-title">Performance</div>
          <div className="fg">
            <label className="input-label">
              Copy threads <span className="count-chip">{cfg.performance?.concurrency || 4}</span>
            </label>
            <input
              className="fi"
              type="range"
              min="1"
              max="16"
              value={cfg.performance?.concurrency || 4}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, performance: { ...c.performance, concurrency: +e.target.value } } : c
                )
              }
            />
          </div>
          <div className="fg">
            <label className="input-label">Max file size (GB, 0 = no limit)</label>
            <input
              className="fi"
              type="number"
              min="0"
              step="1"
              value={cfg.performance?.max_file_size_gb ?? 5}
              onChange={(e) =>
                setCfg((c) =>
                  c
                    ? { ...c, performance: { ...c.performance, max_file_size_gb: +e.target.value } }
                    : c
                )
              }
            />
          </div>
          <div className="flex items-center gap-12">
            <label className="toggle">
              <input
                type="checkbox"
                checked={cfg.backup?.verify_checksums ?? true}
                onChange={(e) =>
                  setCfg((c) =>
                    c ? { ...c, backup: { ...c.backup, verify_checksums: e.target.checked } } : c
                  )
                }
              />
              <span className="toggle-track" />
              <span className="toggle-thumb" />
            </label>
            <div>
              <div style={{ fontSize: 13, fontWeight: 600 }}>Verify checksums after copy</div>
              <div className="text-xs text-tertiary">
                Slower but detects corruption. Recommended.
              </div>
            </div>
          </div>
          <div className="flex items-center gap-12 mt-12">
            <label className="toggle">
              <input
                type="checkbox"
                aria-label="Deduplicate and compress backups"
                checked={cfg.backup?.dedup_enabled ?? true}
                onChange={(e) =>
                  setCfg((c) =>
                    c ? { ...c, backup: { ...c.backup, dedup_enabled: e.target.checked } } : c
                  )
                }
              />
              <span className="toggle-track" />
              <span className="toggle-thumb" />
            </label>
            <div>
              <div style={{ fontSize: 13, fontWeight: 600 }}>Deduplicate and compress backups</div>
              <div className="text-xs text-tertiary">
                Stores unique chunks once with zstd compression. Saves space when files repeat or
                change a little. Old backups stay restorable.
              </div>
            </div>
          </div>
          <div className="flex items-center gap-12 mt-12">
            <label className="toggle">
              <input
                type="checkbox"
                aria-label="Snapshot open files (VSS)"
                checked={cfg.backup?.vss_enabled ?? true}
                onChange={(e) =>
                  setCfg((c) =>
                    c ? { ...c, backup: { ...c.backup, vss_enabled: e.target.checked } } : c
                  )
                }
              />
              <span className="toggle-track" />
              <span className="toggle-thumb" />
            </label>
            <div>
              <div style={{ fontSize: 13, fontWeight: 600 }}>Snapshot open files (VSS)</div>
              <div className="text-xs text-tertiary">
                Reads open accounting files from a read-only Windows snapshot. Needs the GhostBackup
                VSS service.
              </div>
            </div>
          </div>
          {vss && (cfg.backup?.vss_enabled ?? true) && !vss.available && (
            <div className="alert alert-warn mt-12">
              <span className="alert-icon" aria-label="Warning" role="img">
                <Icon name="alert" size={15} />
              </span>
              <span>{vss.reason || "VSS snapshot service is not available."}</span>
            </div>
          )}
          {vss && (cfg.backup?.vss_enabled ?? true) && vss.available && (
            <div className="text-xs text-tertiary mt-8">
              VSS service ready{vss.service_version ? ` · version ${vss.service_version}` : ""}.
              Open files are copied from the snapshot. Locked-file retry stays on as a fallback.
            </div>
          )}
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-head mb-12">
          <div className="card-title">
            Offsite cloud backup <span className="text-xs text-tertiary">S3-compatible</span>
          </div>
          <button
            className="btn btn-primary btn-sm"
            onClick={() => saveCloud()}
            disabled={cloudSaving || cloudBusy}
          >
            {cloudSaving ? "Saving…" : "Save cloud"}
          </button>
        </div>
        <div className="text-sm text-secondary mb-12">
          Copies encrypted chunks and backup files to S3-compatible storage (Backblaze B2,
          Cloudflare R2, Wasabi, AWS S3, MinIO). Backup encryption must be on.
        </div>
        {cloudMessage && <div className="alert alert-ok mb-12">{cloudMessage}</div>}
        <div className="flex items-center gap-12 mb-12">
          <label className="toggle">
            <input
              type="checkbox"
              aria-label="Sync backups to cloud"
              checked={cloudEnabled}
              onChange={(e) =>
                setCfg((c) => (c ? { ...c, cloud: { ...c.cloud, enabled: e.target.checked } } : c))
              }
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div>
            <div style={{ fontSize: 13, fontWeight: 600 }}>Sync backups to cloud</div>
            <div className="text-xs text-tertiary">
              Copies new encrypted chunks and files to offsite storage. Old cloud objects are
              removed when local backups are pruned.
            </div>
          </div>
        </div>
        <div className="grid-2" style={{ gap: 12 }}>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="cloud-endpoint">
              Endpoint URL
            </label>
            <input
              id="cloud-endpoint"
              className="fi mono"
              value={cfg.cloud?.endpoint || ""}
              placeholder="https://s3.eu-central-003.backblazeb2.com"
              onChange={(e) =>
                setCfg((c) => (c ? { ...c, cloud: { ...c.cloud, endpoint: e.target.value } } : c))
              }
            />
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="cloud-region">
              Region
            </label>
            <input
              id="cloud-region"
              className="fi mono"
              value={cfg.cloud?.region || "auto"}
              placeholder="auto"
              onChange={(e) =>
                setCfg((c) => (c ? { ...c, cloud: { ...c.cloud, region: e.target.value } } : c))
              }
            />
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="cloud-bucket">
              Bucket
            </label>
            <input
              id="cloud-bucket"
              className="fi mono"
              value={cfg.cloud?.bucket || ""}
              placeholder="firm-ghostbackup"
              onChange={(e) =>
                setCfg((c) => (c ? { ...c, cloud: { ...c.cloud, bucket: e.target.value } } : c))
              }
            />
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="cloud-prefix">
              Prefix
            </label>
            <input
              id="cloud-prefix"
              className="fi mono"
              value={cfg.cloud?.prefix || "ghostbackup"}
              placeholder="ghostbackup"
              onChange={(e) =>
                setCfg((c) => (c ? { ...c, cloud: { ...c.cloud, prefix: e.target.value } } : c))
              }
            />
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="cloud-access-key">
              Access key ID
            </label>
            <input
              id="cloud-access-key"
              className="fi mono"
              value={cfg.cloud?.access_key_id || ""}
              placeholder="Access key ID"
              autoComplete="off"
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, cloud: { ...c.cloud, access_key_id: e.target.value } } : c
                )
              }
            />
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="cloud-secret">
              Secret access key
            </label>
            <input
              id="cloud-secret"
              className="fi mono"
              type="password"
              value={cloudSecret}
              placeholder={
                cloud?.has_secret ? "Saved — enter a new key to replace" : "Secret access key"
              }
              autoComplete="new-password"
              onChange={(e) => setCloudSecret(e.target.value)}
            />
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="cloud-lock-days">
              Keep deleted cloud copies (days)
            </label>
            <input
              id="cloud-lock-days"
              className="fi mono"
              type="number"
              min={0}
              max={3650}
              value={cfg.cloud?.lock_days ?? 30}
              onChange={(e) =>
                setCfg((c) => (c ? { ...c, cloud: { ...c.cloud, lock_days: +e.target.value } } : c))
              }
            />
          </div>
        </div>
        <div className="text-xs text-tertiary mt-8">
          Cloud sync will not delete objects uploaded within this window. 0 turns the lock off. The
          offline drive copy gives stronger protection.
        </div>
        <div className="flex items-center gap-12 mt-12">
          <label className="toggle">
            <input
              type="checkbox"
              aria-label="Sync after each backup"
              checked={cfg.cloud?.sync_after_backup ?? true}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, cloud: { ...c.cloud, sync_after_backup: e.target.checked } } : c
                )
              }
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div>
            <div style={{ fontSize: 13, fontWeight: 600 }}>Sync after each backup</div>
            <div className="text-xs text-tertiary">
              Uploads new data right after a successful backup. You can also press Sync now.
            </div>
          </div>
        </div>
        {cloud && cloudEnabled && !cloud.available && (
          <div className="alert alert-warn mt-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>{cloud.reason || "Cloud sync is not ready."}</span>
          </div>
        )}
        <div className="text-xs text-tertiary mt-8">{cloudSummary}</div>
        <div className="flex gap-8 mt-12">
          <button
            className="btn btn-secondary btn-sm"
            onClick={testCloudConnection}
            disabled={cloudBusy || cloudSaving}
          >
            Test connection
          </button>
          <button
            className="btn btn-secondary btn-sm"
            onClick={syncCloudNow}
            disabled={
              cloudBusy || cloudSaving || !!cloud?.syncing || !cloud?.enabled || !cloud?.available
            }
          >
            Sync now
          </button>
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-head mb-12">
          <div className="card-title">
            Source folders
            <span className="count-chip">
              {sources.filter((s) => s.enabled !== false).length} active
            </span>
          </div>
          <button className="btn btn-secondary btn-sm" onClick={() => setAddingFolder((v) => !v)}>
            {addingFolder ? "Cancel" : "Add folder"}
          </button>
        </div>

        {addingFolder && (
          <div className="inset-form">
            <div className="fg mb-8">
              <label className="input-label">Display label</label>
              <input
                className="fi"
                placeholder="e.g. Client Documents"
                value={newFolder.label}
                onChange={(e) => setNewFolder((f) => ({ ...f, label: e.target.value }))}
              />
            </div>
            <div className="fg" style={{ marginBottom: 12 }}>
              <label className="input-label">Folder path</label>
              <div className="flex gap-8">
                <input
                  className="fi flex-1 mono"
                  placeholder="C:\Users\Shared\Documents"
                  value={newFolder.path}
                  onChange={(e) => setNewFolder((f) => ({ ...f, path: e.target.value }))}
                />
                <button className="btn btn-secondary btn-sm" onClick={pickFolderPath}>
                  Browse…
                </button>
              </div>
            </div>
            <div className="flex gap-8">
              <button
                className="btn btn-primary btn-sm"
                onClick={addFolder}
                disabled={!newFolder.label || !newFolder.path}
              >
                Add Folder
              </button>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => {
                  setAddingFolder(false);
                  setNewFolder({ label: "", path: "", enabled: true });
                }}
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {sources.length === 0 ? (
          <div className="empty">
            <div className="empty-icon">No folders yet</div>
            No source folders added yet. Add a folder to start backing up.
          </div>
        ) : (
          sources.map((s) => (
            <div
              className="site-row"
              key={s.label || s.name}
              style={{ opacity: s.enabled !== false ? 1 : 0.5 }}
            >
              <label className="toggle">
                <input
                  type="checkbox"
                  checked={s.enabled !== false}
                  onChange={(e) => toggleFolder(s.label || s.name || "", e.target.checked)}
                />
                <span className="toggle-track" />
                <span className="toggle-thumb" />
              </label>
              <div className="site-body">
                <div className="site-name">{s.label || s.name}</div>
                <div className="site-path mono">{s.path}</div>
              </div>
              <button
                className="btn btn-ghost btn-sm site-remove"
                onClick={() => removeFolder(s.label || s.name || "")}
              >
                Remove
              </button>
            </div>
          ))
        )}
      </div>

      <div className="card mb-16">
        <div className="card-head mb-12">
          <div className="card-title">Exclusions</div>
          <span className="text-xs text-tertiary">Wildcards allowed</span>
        </div>
        <div className="text-sm text-secondary mb-12">
          Files or folders matching these patterns are skipped on every run.
        </div>
        <div className="flex gap-8">
          <input
            className="fi flex-1 mono"
            placeholder="e.g.  ~$*  or  *.tmp  or  Thumbs.db"
            value={newEx}
            onChange={(e) => setNewEx(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && addEx()}
          />
          <button className="btn btn-secondary btn-sm" onClick={addEx}>
            Add
          </button>
        </div>
        <div className="tag-list">
          {(cfg.backup?.exclude_patterns || []).map((p) => (
            <span className="tag" key={p}>
              {p}
              <span
                className="tag-x"
                onClick={() => remEx(p)}
                role="button"
                aria-label={`Remove ${p}`}
              >
                <Icon name="close" size={11} />
              </span>
            </span>
          ))}
        </div>
      </div>

      <div className="form-actions">
        <button className="btn btn-primary" onClick={save} disabled={saving}>
          {saving ? "Saving…" : saved ? "Saved" : "Save Configuration"}
        </button>
        <button className="btn btn-secondary" onClick={() => api.startRun({ full: true })}>
          <Icon name="play" size={12} />
          Run Full Backup Now
        </button>
      </div>
    </div>
  );
}
