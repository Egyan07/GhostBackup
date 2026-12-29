import { useState, useEffect } from "react";
import api from "../api-client";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type {
  BackupConfig,
  SsdStorage,
  WatcherStatus,
  DrillStatus,
  HealthData,
  SecurityStatus,
} from "../types";

function KeyRotationModal({
  newKey,
  onConfirm,
  onCancel,
}: {
  newKey: string;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const [copied, setCopied] = useState(false);

  const copy = () => {
    navigator.clipboard.writeText(newKey).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  };

  return (
    <div className="modal-overlay" role="dialog" aria-modal="true" aria-labelledby="kr-title">
      <div className="modal-box">
        <div id="kr-title" className="modal-title modal-title-danger">
          <Icon name="alert" size={16} />
          Confirm Key Rotation
        </div>
        <p className="text-sm text-secondary" style={{ lineHeight: 1.6, marginBottom: 16 }}>
          A new encryption key has been generated. Before you continue:
        </p>
        <ul className="modal-list">
          <li>
            All <strong>future</strong> backups will be encrypted with the new key.
          </li>
          <li>
            <strong>Existing</strong> backups on the SSD remain encrypted with the old key — keep
            the old key if you ever need to restore them.
          </li>
          <li>
            You <strong>must</strong> update <code className="inline-code">.env.local</code> with
            the new key before restarting GhostBackup.
          </li>
        </ul>
        <div className="key-display">{newKey}</div>
        <div className="flex gap-8 mb-16">
          <button className="btn btn-secondary btn-sm" onClick={copy}>
            {copied ? "Copied" : "Copy Key"}
          </button>
        </div>
        <div className="flex gap-10">
          <button className="btn btn-danger" onClick={onConfirm}>
            I have saved the key — Activate
          </button>
          <button className="btn btn-ghost" onClick={onCancel}>
            Cancel
          </button>
        </div>
      </div>
    </div>
  );
}

export default function Settings() {
  const [cfg, setCfg] = useState<BackupConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);
  const [testMsg, setTestMsg] = useState<string | null>(null);
  const [pruneMsg, setPruneMsg] = useState<string | null>(null);
  const [verifyMsg, setVerifyMsg] = useState<string | null>(null);
  const [saving, setSaving] = useState<Record<string, boolean>>({});
  const [ssdStatus, setSsdStatus] = useState<SsdStorage | null>(null);
  const [watcherStatus, setWatcherStatus] = useState<WatcherStatus | null>(null);
  const [watcherMsg, setWatcherMsg] = useState<string | null>(null);
  const [pendingKey, setPendingKey] = useState<string | null>(null);
  const [keyMsg, setKeyMsg] = useState<string | null>(null);
  const [currentKey, setCurrentKey] = useState<{ key: string; envFile: string } | null>(null);
  const [showKey, setShowKey] = useState(false);
  const [keyCopied, setKeyCopied] = useState(false);
  const [drillStatus, setDrillStatus] = useState<DrillStatus | null>(null);
  const [healthData, setHealthData] = useState<HealthData | null>(null);
  const [securityStatus, setSecurityStatus] = useState<SecurityStatus | null>(null);
  const [securityMsg, setSecurityMsg] = useState<string | null>(null);
  const [confirmResume, setConfirmResume] = useState(false);

  useEffect(() => {
    Promise.all([
      api.getConfig(),
      api.ssdStatus().catch(() => null),
      api.watcherStatus().catch(() => null),
      api.drillStatus().catch(() => null),
      api.health().catch(() => null),
    ])
      .then(([c, s, w, d, h]) => {
        setCfg(c);
        setSsdStatus(s);
        setWatcherStatus(w);
        setDrillStatus(d);
        setHealthData(h);
      })
      .catch((e) => setError(e as Error))
      .finally(() => setLoading(false));
    api
      .securityStatus?.()
      .then((sec) => {
        if (sec) setSecurityStatus(sec);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    window.ghostbackup
      ?.getEncryptionKey?.()
      .then((info) => {
        if (info?.key) setCurrentKey({ key: info.key, envFile: info.envFile });
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (!securityStatus?.offline?.copying) return;
    const id = setInterval(() => {
      api
        .securityStatus?.()
        .then((sec) => {
          if (sec) setSecurityStatus(sec);
        })
        .catch(() => undefined);
    }, 1500);
    return () => clearInterval(id);
  }, [securityStatus?.offline?.copying]);

  const refreshSsd = () =>
    api
      .ssdStatus()
      .then(setSsdStatus)
      .catch(() => {});
  const refreshWatcher = () =>
    api
      .watcherStatus()
      .then(setWatcherStatus)
      .catch(() => {});

  const refreshSecurity = () =>
    api
      .securityStatus?.()
      .then((sec) => {
        if (sec) setSecurityStatus(sec);
      })
      .catch(() => {});

  const saveSecurity = async () => {
    setSaving((s) => ({ ...s, sec: true }));
    setSecurityMsg(null);
    try {
      if (!api.updateSecurity) throw new Error("Security settings are not available");
      const res = await api.updateSecurity({
        ransomware_guard: cfg?.security?.ransomware_guard ?? true,
        mass_change_guard: cfg?.security?.mass_change_guard ?? true,
        ransom_extensions: cfg?.security?.ransom_extensions ?? true,
        canary_files: cfg?.security?.canary_files ?? true,
        mass_change_percent: cfg?.security?.mass_change_percent ?? 30,
        mass_change_min_files: cfg?.security?.mass_change_min_files ?? 25,
        offline_enabled: cfg?.offline?.enabled ?? false,
        offline_path: cfg?.offline?.path || "",
        offline_auto_eject: cfg?.offline?.auto_eject ?? true,
      });
      if (res?.security) setSecurityStatus(res.security);
      setSecurityMsg("Security settings saved");
    } catch (e) {
      setError(e as Error);
    } finally {
      setSaving((s) => ({ ...s, sec: false }));
    }
  };

  const resumeBackups = async () => {
    setSecurityMsg(null);
    try {
      if (!api.resumeBackups) throw new Error("Resume is not available");
      const res = await api.resumeBackups();
      if (res?.security) setSecurityStatus(res.security);
      setConfirmResume(false);
      setSecurityMsg("Backups resumed");
    } catch (e) {
      setError(e as Error);
    }
  };

  const copyOfflineNow = async () => {
    setSecurityMsg(null);
    try {
      if (!api.copyOfflineNow) throw new Error("Offline copy is not available");
      await api.copyOfflineNow();
      setSecurityMsg("Offline copy started");
      await refreshSecurity();
    } catch (e) {
      setError(e as Error);
    }
  };

  const copyCurrentKey = () => {
    if (!currentKey) return;
    navigator.clipboard
      .writeText(currentKey.key)
      .then(() => {
        setKeyCopied(true);
        setTimeout(() => setKeyCopied(false), 2000);
      })
      .catch(() => {});
  };

  if (loading) return <LoadingState />;

  return (
    <div className="flex flex-col gap-16">
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      {/* SSD Health */}
      <div className="card">
        <div className="card-head" style={{ marginBottom: 16 }}>
          <div className="card-title">SSD health & status</div>
          <button className="btn btn-ghost btn-sm" onClick={refreshSsd}>
            <Icon name="refresh" size={12} />
            Refresh
          </button>
        </div>
        {!ssdStatus || ssdStatus.status !== "ok" ? (
          <div className="alert alert-error">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <div>
              <div style={{ fontWeight: 600, marginBottom: 3 }}>SSD Unavailable</div>
              <div style={{ fontSize: 12 }}>
                {ssdStatus?.error || "No SSD path configured or drive not mounted."}
              </div>
            </div>
          </div>
        ) : (
          <div>
            <div className="grid-3 mb-16" style={{ gap: 10 }}>
              {[
                { label: "Drive", value: ssdStatus.path || "—", mono: true },
                {
                  label: "Status",
                  value: <span className="pill pill-success">Mounted</span>,
                  mono: false,
                },
                { label: "File System", value: ssdStatus.fs_type || "—", mono: true },
                { label: "Total", value: `${ssdStatus.total_gb?.toFixed(1)} GB`, mono: false },
                { label: "Used", value: `${ssdStatus.used_gb?.toFixed(1)} GB`, mono: false },
                {
                  label: "Free",
                  value: `${ssdStatus.available_gb?.toFixed(1)} GB`,
                  color: (ssdStatus.available_gb ?? 0) < 10 ? "var(--red)" : "var(--green)",
                  mono: false,
                },
              ].map((s) => (
                <div key={s.label} className="stat-card">
                  <div className="text-xs text-tertiary mb-4">{s.label}</div>
                  <div
                    className={`stat-card-value${s.mono ? " mono" : ""}`}
                    style={{ color: s.color || undefined }}
                  >
                    {s.value}
                  </div>
                </div>
              ))}
            </div>
            <div className="mb-8">
              <div className="flex justify-between text-xs text-tertiary mb-4">
                <span>Disk usage</span>
                <span>{((ssdStatus.used_gb / ssdStatus.total_gb) * 100).toFixed(1)}% used</span>
              </div>
              <div className="prog-track" style={{ height: 6 }}>
                <div
                  className="prog-fill"
                  style={{
                    width: `${(ssdStatus.used_gb / ssdStatus.total_gb) * 100}%`,
                    background:
                      ssdStatus.used_gb / ssdStatus.total_gb > 0.85
                        ? "var(--red)"
                        : ssdStatus.used_gb / ssdStatus.total_gb > 0.65
                          ? "var(--amber)"
                          : undefined,
                  }}
                />
              </div>
            </div>
            {(ssdStatus.available_gb ?? 0) < 10 && (
              <div className="alert alert-warn mt-12">
                <span className="alert-icon" aria-label="Warning" role="img">
                  <Icon name="alert" size={15} />
                </span>
                <span>
                  Less than 10 GB free on backup drive. Consider pruning old backups or freeing
                  space.
                </span>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Real-Time Watcher */}
      <div className="card">
        <div className="card-head mb-12">
          <div className="card-title">Real-time file watcher</div>
          <button className="btn btn-ghost btn-sm" onClick={refreshWatcher}>
            <Icon name="refresh" size={12} />
            Refresh
          </button>
        </div>
        <div className="text-sm text-secondary mb-16 measure">
          When enabled, GhostBackup watches your source folders for changes and triggers an
          incremental backup automatically. Changes are debounced for{" "}
          <strong>{watcherStatus?.debounce_seconds ?? 5}s</strong> of silence before a backup fires,
          with a <strong>{watcherStatus?.cooldown_seconds ?? 30}s</strong> cooldown between runs per
          folder. Changes saved during a running backup run when it ends.
        </div>
        <div className="flex items-center gap-12 mb-16">
          <span className={`pill ${watcherStatus?.running ? "pill-success" : "pill-idle"}`}>
            <span className="pill-dot" />
            {watcherStatus?.running ? "Watching" : "Stopped"}
          </span>
          {watcherStatus?.running ? (
            <button
              className="btn btn-danger btn-sm"
              onClick={async () => {
                setWatcherMsg(null);
                try {
                  const r = await api.watcherStop();
                  setWatcherStatus(r);
                  setWatcherMsg("Watcher stopped");
                } catch (e) {
                  setWatcherMsg(`Failed: ${(e as Error).message}`);
                }
              }}
            >
              Stop Watcher
            </button>
          ) : (
            <button
              className="btn btn-primary btn-sm"
              onClick={async () => {
                setWatcherMsg(null);
                try {
                  const r = await api.watcherStart();
                  setWatcherStatus(r);
                  setWatcherMsg("Watcher started");
                } catch (e) {
                  setWatcherMsg(`Failed: ${(e as Error).message}`);
                }
              }}
            >
              Start Watcher
            </button>
          )}
          {watcherMsg && (
            <span
              style={{
                fontSize: 12,
                color: watcherMsg.startsWith("Failed") ? "var(--red)" : "var(--green)",
              }}
            >
              {watcherMsg}
            </span>
          )}
        </div>
        {watcherStatus?.sources && watcherStatus.sources.length > 0 ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {watcherStatus.sources.map((s) => (
              <div
                key={s.label}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  padding: "8px 12px",
                  background: "var(--bg-raised)",
                  borderRadius: "var(--r-md)",
                  border: "1px solid var(--border-subtle)",
                  fontSize: 12,
                }}
              >
                <span style={{ fontWeight: 600, minWidth: 120, color: "var(--text-primary)" }}>
                  {s.label}
                </span>
                <span
                  className="text-tertiary"
                  style={{
                    flex: 1,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    fontFamily: "var(--font-mono)",
                    fontSize: 11,
                  }}
                >
                  {s.path}
                </span>
                {(s.pending_changes ?? 0) > 0 && (
                  <span className="text-amber semibold">{s.pending_changes} pending</span>
                )}
                {s.last_triggered && (
                  <span className="text-tertiary">Last triggered: {s.last_triggered}</span>
                )}
              </div>
            ))}
          </div>
        ) : !watcherStatus?.running && (cfg?.sources?.length ?? 0) > 0 ? (
          <div className="alert alert-info">
            <span className="alert-icon" aria-label="Info" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              Watcher is stopped. Your source folders are not being watched. Click{" "}
              <strong>Start Watcher</strong> to watch them.
            </span>
          </div>
        ) : (
          <div className="alert alert-info">
            <span className="alert-icon" aria-label="Info" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              No sources are being watched. Add source folders in <strong>Backup Config</strong>{" "}
              first.
            </span>
          </div>
        )}
      </div>

      {/* Ransomware protection & offline drive copy */}
      <div className="card">
        <div className="card-head mb-12">
          <div className="card-title">Ransomware protection &amp; offline copy</div>
          <button className="btn btn-primary btn-sm" onClick={saveSecurity} disabled={saving.sec}>
            {saving.sec ? "Saving…" : "Save security"}
          </button>
        </div>

        {securityStatus?.paused && (
          <div className="alert alert-error mb-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: 600, marginBottom: 3 }}>
                Backups are paused after a possible ransomware attack
              </div>
              <div style={{ fontSize: 12 }}>
                {securityStatus.pause?.reason || "Suspicious changes were found."}
              </div>
              <div style={{ fontSize: 12, marginTop: 4 }}>
                Check your files. If they are safe, resume backups.
              </div>
              {confirmResume ? (
                <div className="mt-8">
                  <div style={{ fontSize: 12, marginBottom: 8 }}>
                    Resume backups skips the ransomware guard for the next backup of each source.
                    Make sure you checked the files in the affected folder.
                  </div>
                  <div className="flex gap-8">
                    <button className="btn btn-danger btn-sm" onClick={resumeBackups}>
                      Yes, resume backups
                    </button>
                    <button
                      className="btn btn-secondary btn-sm"
                      onClick={() => setConfirmResume(false)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <button
                  className="btn btn-danger btn-sm mt-8"
                  onClick={() => setConfirmResume(true)}
                >
                  Resume backups
                </button>
              )}
            </div>
          </div>
        )}

        <div className="text-sm text-secondary mb-12 measure">
          These checks run before each backup. When a check hits, the current run stops and all
          backups, cloud sync, and prune stay paused until you resume.
        </div>
        <div className="text-xs text-tertiary mb-12">
          {securityStatus?.baseline?.updated_at
            ? `Mass-change baseline: ${securityStatus.baseline.total_files} files protected, last updated ${securityStatus.baseline.updated_at.slice(0, 16).replace("T", " ")} UTC.`
            : "Mass-change baseline: not saved yet. The first completed backup will save it."}
        </div>

        <div className="flex items-center gap-12 mb-12">
          <label className="toggle">
            <input
              type="checkbox"
              aria-label="Ransomware guard"
              checked={cfg?.security?.ransomware_guard ?? true}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, security: { ...c.security, ransomware_guard: e.target.checked } } : c
                )
              }
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div>
            <div style={{ fontSize: 13, fontWeight: 600 }}>Ransomware guard</div>
            <div className="text-xs text-tertiary">Master switch for the checks below.</div>
          </div>
        </div>

        <div className="flex items-center gap-12 mb-12">
          <label className="toggle">
            <input
              type="checkbox"
              aria-label="Mass-change guard"
              checked={cfg?.security?.mass_change_guard ?? true}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, security: { ...c.security, mass_change_guard: e.target.checked } } : c
                )
              }
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 13, fontWeight: 600 }}>Mass-change guard</div>
            <div className="text-xs text-tertiary">
              Alerts when many files change or disappear in one run, compared with the last clean
              backup.
            </div>
            <div className="flex gap-12 mt-8">
              <div className="fg" style={{ marginBottom: 0, width: 150 }}>
                <label className="input-label" htmlFor="mass-change-percent">
                  Change threshold (%)
                </label>
                <input
                  id="mass-change-percent"
                  className="fi"
                  type="number"
                  min={1}
                  max={100}
                  value={cfg?.security?.mass_change_percent ?? 30}
                  onChange={(e) =>
                    setCfg((c) =>
                      c
                        ? {
                            ...c,
                            security: { ...c.security, mass_change_percent: +e.target.value },
                          }
                        : c
                    )
                  }
                />
              </div>
              <div className="fg" style={{ marginBottom: 0, width: 170 }}>
                <label className="input-label" htmlFor="mass-change-min-files">
                  Minimum files
                </label>
                <input
                  id="mass-change-min-files"
                  className="fi"
                  type="number"
                  min={1}
                  max={100000}
                  value={cfg?.security?.mass_change_min_files ?? 25}
                  onChange={(e) =>
                    setCfg((c) =>
                      c
                        ? {
                            ...c,
                            security: { ...c.security, mass_change_min_files: +e.target.value },
                          }
                        : c
                    )
                  }
                />
              </div>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-12 mb-12">
          <label className="toggle">
            <input
              type="checkbox"
              aria-label="Ransom extension guard"
              checked={cfg?.security?.ransom_extensions ?? true}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, security: { ...c.security, ransom_extensions: e.target.checked } } : c
                )
              }
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div>
            <div style={{ fontSize: 13, fontWeight: 600 }}>Ransom extension guard</div>
            <div className="text-xs text-tertiary">
              Flags new or changed files with a known ransomware extension such as .locked or
              .encrypted.
            </div>
          </div>
        </div>

        <div className="flex items-center gap-12 mb-16">
          <label className="toggle">
            <input
              type="checkbox"
              aria-label="Canary files"
              checked={cfg?.security?.canary_files ?? true}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, security: { ...c.security, canary_files: e.target.checked } } : c
                )
              }
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div>
            <div style={{ fontSize: 13, fontWeight: 600 }}>Canary files</div>
            <div className="text-xs text-tertiary">
              Adds a small marker file ({securityStatus?.canary_filename || ".ghostbackup-canary"})
              to each source folder. It is skipped by backups and watches for changes.
            </div>
          </div>
        </div>

        <div className="card-title" style={{ marginTop: 8 }}>
          Offline drive copy
        </div>
        <div className="text-sm text-secondary mb-12 measure">
          Copies the encrypted backup store and manifest to a removable drive. With auto-eject on,
          Windows ejects the drive after each copy so it stays offline.
        </div>
        <div className="flex items-center gap-12 mb-12">
          <label className="toggle">
            <input
              type="checkbox"
              aria-label="Copy to offline drive"
              checked={cfg?.offline?.enabled ?? false}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, offline: { ...c.offline, enabled: e.target.checked } } : c
                )
              }
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div>
            <div style={{ fontSize: 13, fontWeight: 600 }}>Copy to offline drive after backup</div>
            <div className="text-xs text-tertiary">
              The drive must be connected. Choose an empty folder on the drive the first time.
            </div>
          </div>
        </div>
        <div className="grid-2" style={{ gap: 12 }}>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="offline-path">
              Offline copy folder
            </label>
            <input
              id="offline-path"
              className="fi mono"
              value={cfg?.offline?.path || ""}
              placeholder="E:\\GhostBackupOffline"
              onChange={(e) =>
                setCfg((c) => (c ? { ...c, offline: { ...c.offline, path: e.target.value } } : c))
              }
            />
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="offline-eject">
              Eject drive after copy
            </label>
            <select
              id="offline-eject"
              className="fi"
              value={cfg?.offline?.auto_eject === false ? "no" : "yes"}
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, offline: { ...c.offline, auto_eject: e.target.value === "yes" } } : c
                )
              }
            >
              <option value="yes">Yes, eject after copy</option>
              <option value="no">No, keep the drive mounted</option>
            </select>
          </div>
        </div>
        <div className="text-xs text-tertiary mt-8">
          {securityStatus?.offline?.copying
            ? "Offline copy is running…"
            : securityStatus?.offline?.connected
              ? "Offline drive folder is reachable."
              : securityStatus?.offline?.reason || "Offline drive status is not loaded yet."}
        </div>
        {securityStatus?.offline?.last_error && (
          <div className="alert alert-warn mt-8">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>{securityStatus.offline.last_error}</span>
          </div>
        )}
        {securityStatus?.offline?.last_result && !securityStatus.offline.last_error && (
          <div className="text-xs text-tertiary mt-8">
            Last copy{" "}
            {securityStatus.offline.last_copy
              ? securityStatus.offline.last_copy.slice(0, 19).replace("T", " ")
              : "done"}{" "}
            · {securityStatus.offline.last_result.copied} copied,{" "}
            {securityStatus.offline.last_result.deleted} removed,{" "}
            {securityStatus.offline.last_result.skipped} skipped
            {securityStatus.offline.last_result.eject_error
              ? ` · Eject failed: ${securityStatus.offline.last_result.eject_error}`
              : securityStatus.offline.last_result.ejected
                ? " · Drive ejected"
                : ""}
          </div>
        )}
        <div className="flex gap-10 items-center mt-12">
          <button
            className="btn btn-secondary btn-sm"
            onClick={copyOfflineNow}
            disabled={
              !securityStatus?.offline?.enabled ||
              !securityStatus?.offline?.connected ||
              !!securityStatus?.offline?.copying ||
              saving.sec
            }
          >
            Copy now
          </button>
          {securityMsg && (
            <span
              style={{
                fontSize: 12,
                color: "var(--green)",
              }}
            >
              {securityMsg}
            </span>
          )}
        </div>
      </div>

      {/* Email Alerts */}
      <div className="card">
        <div className="card-title">Email Alerts</div>
        <div className="grid-2">
          {[
            { label: "SMTP Host", key: "host" as const },
            { label: "SMTP Port", key: "port" as const, type: "number" as const },
            { label: "From Address", key: "user" as const },
          ].map((f) => (
            <div className="fg" key={f.key}>
              <label className="input-label">{f.label}</label>
              <input
                className="fi"
                type={f.type || "text"}
                value={cfg?.smtp?.[f.key] ?? ""}
                onChange={(e) =>
                  setCfg((c) =>
                    c
                      ? {
                          ...c,
                          smtp: {
                            ...c.smtp,
                            [f.key]: f.type === "number" ? +e.target.value : e.target.value,
                          },
                        }
                      : c
                  )
                }
              />
            </div>
          ))}
          <div className="fg">
            <label className="input-label">Alert recipients (comma-separated)</label>
            <input
              className="fi"
              value={(cfg?.smtp?.recipients || []).join(", ")}
              onChange={(e) =>
                setCfg((c) =>
                  c
                    ? {
                        ...c,
                        smtp: {
                          ...c.smtp,
                          recipients: e.target.value
                            .split(",")
                            .map((r) => r.trim())
                            .filter(Boolean),
                        },
                      }
                    : c
                )
              }
            />
          </div>
        </div>
        <div className="flex gap-10 items-center">
          <button
            className="btn btn-secondary btn-sm"
            onClick={async () => {
              setSaving((s) => ({ ...s, smtp: true }));
              try {
                await api.updateSmtp({
                  host: cfg?.smtp?.host,
                  port: cfg?.smtp?.port,
                  user: cfg?.smtp?.user,
                  recipients: cfg?.smtp?.recipients,
                });
              } catch (e) {
                setError(e as Error);
              } finally {
                setSaving((s) => ({ ...s, smtp: false }));
              }
            }}
            disabled={saving.smtp}
          >
            {saving.smtp ? "Saving…" : "Save SMTP"}
          </button>
          <button
            className="btn btn-ghost btn-sm"
            onClick={async () => {
              setTestMsg(null);
              try {
                await api.testSmtp();
                setTestMsg("Test email sent successfully");
              } catch (e) {
                setTestMsg(`Failed: ${(e as Error).message}`);
              }
            }}
          >
            Send Test Email
          </button>
          {testMsg && (
            <span className={`text-sm ${testMsg.startsWith("Failed") ? "text-red" : "text-green"}`}>
              {testMsg}
            </span>
          )}
        </div>
      </div>

      {/* Retention */}
      <div className="card">
        <div className="card-title">Retention Policy</div>
        <div className="grid-2 mb-16">
          {[
            { k: "all_versions_days" as const, label: "Keep all file versions", min: 7, max: 365 },
            { k: "daily_days" as const, label: "Keep daily backups", min: 7, max: 365 },
            { k: "weekly_days" as const, label: "Keep weekly snapshots", min: 2555, max: 3650 },
            { k: "guard_days" as const, label: "Safety guard window", min: 7, max: 30 },
          ].map((f) => (
            <div className="fg" style={{ marginBottom: 0 }} key={f.k}>
              <label className="input-label">{f.label}</label>
              <input
                className="fi"
                type="number"
                min={f.min}
                max={f.max}
                value={cfg?.retention?.[f.k] || f.min}
                onChange={(e) =>
                  setCfg((c) =>
                    c ? { ...c, retention: { ...c.retention, [f.k]: +e.target.value } } : c
                  )
                }
              />
            </div>
          ))}
        </div>
        <div className="dry-run-row">
          <label className="toggle">
            <input
              type="checkbox"
              checked={cfg?.retention?.auto_prune !== false}
              aria-label="Auto-prune old backups"
              onChange={(e) =>
                setCfg((c) =>
                  c ? { ...c, retention: { ...c.retention, auto_prune: e.target.checked } } : c
                )
              }
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div>
            <div className="text-primary semibold">
              Prune automatically after each successful backup{" "}
              <span
                className={cfg?.retention?.auto_prune !== false ? "text-green" : "text-tertiary"}
              >
                {cfg?.retention?.auto_prune !== false ? "(on)" : "(off)"}
              </span>
            </div>
            <div className="text-xs text-tertiary">
              Old backup files beyond the retention periods are deleted from the SSD after a backup
              run. Files inside the guard and immutability windows are kept.
            </div>
          </div>
        </div>
        <div className="alert alert-info mb-12">
          <span className="alert-icon" aria-label="Protected" role="img">
            <Icon name="shield" size={15} />
          </span>
          <span>
            Backups within the <strong>{cfg?.retention?.guard_days || 7}-day</strong> safety window
            are never pruned automatically.
          </span>
        </div>
        <div className="flex gap-10 items-center">
          <button
            className="btn btn-secondary btn-sm"
            onClick={async () => {
              setSaving((s) => ({ ...s, ret: true }));
              try {
                await api.updateRetention({
                  all_versions_days: cfg?.retention?.all_versions_days ?? 30,
                  daily_days: cfg?.retention?.daily_days,
                  weekly_days: cfg?.retention?.weekly_days,
                  guard_days: cfg?.retention?.guard_days,
                  auto_prune: cfg?.retention?.auto_prune !== false,
                });
              } catch (e) {
                setError(e as Error);
              } finally {
                setSaving((s) => ({ ...s, ret: false }));
              }
            }}
            disabled={saving.ret}
          >
            {saving.ret ? "Saving…" : "Save Retention"}
          </button>
          <button
            className="btn btn-danger btn-sm"
            onClick={async () => {
              setPruneMsg(null);
              try {
                await api.runPrune();
                setPruneMsg("Prune job started");
              } catch (e) {
                setPruneMsg(`Failed: ${(e as Error).message}`);
              }
            }}
          >
            Run Prune Now
          </button>
          {pruneMsg && (
            <span
              style={{
                fontSize: 12,
                color: pruneMsg.startsWith("Failed") ? "var(--red)" : "var(--amber)",
              }}
            >
              {pruneMsg}
            </span>
          )}
        </div>
      </div>

      {/* Verify Integrity */}
      <div className="card">
        <div className="card-head mb-12">
          <div className="card-title">Verify integrity</div>
        </div>
        <div className="text-sm text-secondary mb-12 measure">
          Re-hashes all backup files and checks them against the manifest. Run monthly to catch
          silent SSD corruption.
        </div>
        <div className="flex gap-12 items-center">
          <button
            className="btn btn-secondary btn-sm"
            onClick={async () => {
              setVerifyMsg("Verifying…");
              try {
                const r = await api.verifyBackups();
                setVerifyMsg(
                  `${r.verified ?? 0} OK  ·  ${r.failed ?? 0} corrupt  ·  ${r.missing ?? 0} missing`
                );
              } catch (e) {
                setVerifyMsg(`Failed: ${(e as Error).message}`);
              }
            }}
          >
            Verify Integrity Now
          </button>
          {verifyMsg && (
            <span
              style={{
                fontSize: 12,
                color: verifyMsg.startsWith("Failed")
                  ? "var(--red)"
                  : verifyMsg === "Verifying…"
                    ? "var(--text-secondary)"
                    : "var(--green)",
              }}
            >
              {verifyMsg}
            </span>
          )}
        </div>
      </div>

      {/* Restore Drill */}
      <div className="card">
        <div className="card-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <Icon name="shield" size={16} /> Restore Drill
        </div>
        <div className="text-sm text-secondary mb-12" style={{ lineHeight: 1.6 }}>
          Every non-dry-run restore counts as a drill. GhostBackup escalates reminders if no drill
          has been completed in 30 days.
        </div>
        {drillStatus ? (
          <div className="grid-3" style={{ gap: 10, marginBottom: 12 }}>
            {[
              {
                label: "Last Drill",
                value: drillStatus.last_completed
                  ? drillStatus.last_completed.slice(0, 10)
                  : "Never",
              },
              {
                label: "Days Since",
                value:
                  drillStatus.days_since_last != null ? `${drillStatus.days_since_last}d` : "—",
              },
              {
                label: "Next Due",
                value: drillStatus.next_due ? drillStatus.next_due.slice(0, 10) : "—",
              },
            ].map((s) => (
              <div key={s.label} className="stat-card">
                <div className="text-xs text-tertiary mb-4">{s.label}</div>
                <div className="stat-card-value">{s.value}</div>
              </div>
            ))}
          </div>
        ) : (
          <div className="alert alert-info mb-12">
            <span className="alert-icon" aria-label="Info" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              No drill data yet. Run a real (non-dry-run) restore to record the first drill.
            </span>
          </div>
        )}
        {drillStatus?.overdue && (
          <div className="alert alert-warn">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              Restore drill overdue — last completed {drillStatus.days_since_last} days ago. Run a
              test restore from the Restore page.
            </span>
          </div>
        )}
      </div>

      {/* Encryption */}
      <div className="card">
        <div className="card-head mb-12">
          <div className="card-title">Encryption</div>
          <span className={`pill ${cfg?.encryption_active ? "pill-success" : "pill-idle"}`}>
            {cfg?.encryption_active ? "AES-256-GCM" : "Off"}
          </span>
        </div>
        <div className="text-sm text-secondary mb-16 measure">
          GhostBackup encrypts all backup files with AES-256-GCM (streaming). The key is kept in the
          system credential store (Credential Manager or Keychain) and in the key file on this PC.
          Keep a copy on a separate device. If you lose it, your backups cannot be opened.
        </div>
        {currentKey && (
          <div className="text-sm text-secondary mb-16">
            <span style={{ whiteSpace: "nowrap" }}>Key file: </span>
            <code
              style={{
                fontFamily: "var(--font-mono)",
                fontSize: 12,
                wordBreak: "break-all",
                overflowWrap: "anywhere",
              }}
            >
              {currentKey.envFile}
            </code>
          </div>
        )}
        <div className="flex items-center gap-12 mb-16">
          <span className={`pill ${cfg?.encryption_active ? "pill-success" : "pill-idle"}`}>
            {cfg?.encryption_active ? "Encryption Active" : "Encryption Inactive"}
          </span>
          {healthData?.key_storage && (
            <span className="text-xs text-secondary" style={{ fontFamily: "var(--font-mono)" }}>
              Key storage: {healthData.key_storage}
            </span>
          )}
          {!cfg?.encryption_active && (
            <div className="alert alert-warn" style={{ flex: 1, marginBottom: 0 }}>
              <span className="alert-icon" aria-label="Warning" role="img">
                <Icon name="alert" size={15} />
              </span>
              <span>
                No encryption key found in environment. Set{" "}
                <code style={{ fontFamily: "var(--font-mono)", fontSize: 11 }}>
                  GHOSTBACKUP_ENCRYPTION_KEY
                </code>{" "}
                in <code style={{ fontFamily: "var(--font-mono)", fontSize: 11 }}>.env.local</code>{" "}
                to enable encryption.
              </span>
            </div>
          )}
          {cfg?.encryption_active && !cfg?.hkdf_salt_active && (
            <div className="alert alert-warn" style={{ flex: 1, marginBottom: 0 }}>
              <span className="alert-icon" aria-label="Warning" role="img">
                <Icon name="alert" size={15} />
              </span>
              <span>
                No per-installation salt set. Add{" "}
                <code style={{ fontFamily: "var(--font-mono)", fontSize: 11 }}>
                  GHOSTBACKUP_HKDF_SALT
                </code>{" "}
                to <code style={{ fontFamily: "var(--font-mono)", fontSize: 11 }}>.env.local</code>{" "}
                for stronger key isolation. Existing backups are unaffected.
              </span>
            </div>
          )}
        </div>
        <div className="flex gap-10 items-center" style={{ flexWrap: "wrap" }}>
          {currentKey && (
            <>
              <button className="btn btn-secondary btn-sm" onClick={copyCurrentKey}>
                {keyCopied ? "Copied" : "Copy Key"}
              </button>
              <button className="btn btn-secondary btn-sm" onClick={() => setShowKey((v) => !v)}>
                {showKey ? "Hide Key" : "Show Key"}
              </button>
            </>
          )}
          <button
            className="btn btn-secondary btn-sm"
            onClick={async () => {
              setKeyMsg(null);
              try {
                const { key } = await api.generateEncryptionKey();
                setPendingKey(key);
              } catch (e) {
                setKeyMsg(`Failed: ${(e as Error).message}`);
              }
            }}
          >
            Generate New Key
          </button>
          {showKey && currentKey && (
            <div className="key-display" style={{ width: "100%", marginTop: 4, marginBottom: 0 }}>
              {currentKey.key}
            </div>
          )}
          {keyMsg && (
            <span
              style={{
                fontSize: 12,
                color: keyMsg.startsWith("Failed") ? "var(--red)" : "var(--green)",
              }}
            >
              {keyMsg}
            </span>
          )}
        </div>
      </div>

      {pendingKey && (
        <KeyRotationModal
          newKey={pendingKey}
          onConfirm={() => {
            setPendingKey(null);
            setKeyMsg("New key activated — restart GhostBackup to apply");
          }}
          onCancel={() => setPendingKey(null)}
        />
      )}

      {/* Danger Zone */}
      <div className="danger-zone">
        <div style={{ fontWeight: 700, color: "var(--red)", marginBottom: 6 }}>Danger Zone</div>
        <div className="text-sm text-secondary mb-12">
          These actions are irreversible. Proceed with caution.
        </div>
        <button
          className="btn btn-danger btn-sm"
          onClick={() => {
            if (
              confirm(
                "Reset all config to defaults? This cannot be undone.\n\nBackup files on the SSD will not be deleted — only app configuration is reset."
              )
            )
              api.resetConfig().then(() => window.location.reload());
          }}
        >
          Reset All Configuration
        </button>
        <div className="text-xs text-tertiary mt-8">
          Note: Backup files on the SSD will not be deleted — only app configuration is reset.
        </div>
      </div>
    </div>
  );
}
