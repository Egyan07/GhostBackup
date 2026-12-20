import { useState, useEffect } from "react";
import api from "../api-client";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type { BackupConfig as BackupConfigType, SsdStorage, VssStatus } from "../types";

function SsdDriveStatus({ path }: { path?: string }) {
  const [status, setStatus] = useState<SsdStorage | null>(null);

  useEffect(() => {
    if (!path) {
      setStatus(null);
      return;
    }
    api
      .ssdStatus()
      .then(setStatus)
      .catch(() => setStatus(null));
  }, [path]);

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
  const [error, setError] = useState<Error | null>(null);
  const [vss, setVss] = useState<VssStatus | null>(null);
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
  }, []);

  if (loading) return <LoadingState />;
  if (!cfg) return <ErrBanner error={error} />;

  const buildPayload = (c: BackupConfigType) => ({
    ssd_path: c.ssd_path,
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
      setSaved(true);
      setTimeout(() => setSaved(false), 2500);
    } catch (e) {
      setError(e as Error);
    } finally {
      setSaving(false);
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

  return (
    <div>
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      <div className="card mb-16">
        <div className="card-head">
          <div className="card-title">Backup destination</div>
          <span className="text-xs text-tertiary">Local SSD</span>
        </div>
        <div className="flex gap-10 items-center mb-12" style={{ marginTop: 14 }}>
          <input
            className="fi flex-1"
            value={cfg.ssd_path || ""}
            onChange={(e) => setCfg((c) => (c ? { ...c, ssd_path: e.target.value } : c))}
            placeholder="e.g. D:\GhostBackup  or  E:\Backups\Accounts"
          />
          <button className="btn btn-secondary btn-sm" onClick={pickSsd}>
            Browse…
          </button>
          <button className="btn btn-primary btn-sm" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
        <SsdDriveStatus path={cfg.ssd_path} />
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
            <label className="input-label">Max file size (GB)</label>
            <input
              className="fi"
              type="number"
              min="1"
              max="100"
              value={cfg.performance?.max_file_size_gb || 5}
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
