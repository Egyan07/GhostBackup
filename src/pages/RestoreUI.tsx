import { useState, useEffect } from "react";
import api from "../api-client";
import StatusPill from "../components/StatusPill";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type { RunSummary, RestoreResult, RunFile, CloudStatus, RestoreProgress } from "../types";

function formatBytes(bytes?: number): string {
  if (!bytes) return "0 MB";
  const gb = bytes / 1024 ** 3;
  if (gb >= 1) return `${gb.toFixed(2)} GB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

export default function RestoreUI() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [sel, setSel] = useState<RunSummary | null>(null);
  const [selLib, setSelLib] = useState<string | null>(null);
  const [dry, setDry] = useState(true);
  const [overwrite, setOverwrite] = useState(false);
  const [original, setOriginal] = useState(false);
  const [dest, setDest] = useState(
    navigator.platform?.startsWith("Win") ? "C:\\GhostBackup\\Restore" : "/tmp/GhostBackup/Restore"
  );
  const [restoring, setRestoring] = useState(false);
  const [result, setResult] = useState<RestoreResult | null>(null);
  const [error, setError] = useState<Error | string | null>(null);
  const [loading, setLoading] = useState(true);
  const [source, setSource] = useState<"local" | "cloud">("local");
  const [cloud, setCloud] = useState<CloudStatus | null>(null);
  const [loadingRun, setLoadingRun] = useState(false);
  const [files, setFiles] = useState<RunFile[]>([]);
  const [filesLoading, setFilesLoading] = useState(false);
  const [fileSearch, setFileSearch] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [restoreProgress, setRestoreProgress] = useState<RestoreProgress | null>(null);

  useEffect(() => {
    api
      .cloudStatus?.()
      .then(setCloud)
      .catch(() => setCloud(null));
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setRuns([]);
    setSel(null);
    setSelLib(null);
    setFiles([]);
    setPicked([]);
    setFileSearch("");
    setResult(null);
    const loader =
      source === "cloud"
        ? api.getCloudRuns
          ? api.getCloudRuns(20)
          : Promise.reject(new Error("Cloud restore is not available"))
        : api.getRuns(20);
    loader
      .then((d) => {
        if (cancelled) return;
        const ok = (d || []).filter((r) => r.status === "success" || r.status === "partial");
        setRuns(ok);
        if (ok[0]) selectRun(ok[0]);
      })
      .catch((e) => {
        if (!cancelled) setError(e as Error);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [source]);

  const selectRun = async (r: RunSummary) => {
    setSelLib(null);
    setResult(null);
    setFiles([]);
    setPicked([]);
    setFileSearch("");
    setLoadingRun(true);
    try {
      const full =
        source === "cloud"
          ? api.getCloudRun
            ? await api.getCloudRun(r.id)
            : r
          : await api.getRun(r.id);
      setSel(full);
    } catch {
      setSel(r);
    } finally {
      setLoadingRun(false);
    }
  };

  const pickLib = (name: string) => {
    setSelLib(selLib === name ? null : name);
    setResult(null);
    setPicked([]);
    setFileSearch("");
  };

  useEffect(() => {
    if (!sel || !selLib) {
      setFiles([]);
      return;
    }
    let cancelled = false;
    setFilesLoading(true);
    const loader =
      source === "cloud"
        ? api.getCloudRunFiles
          ? api.getCloudRunFiles(sel.id, selLib)
          : Promise.resolve([] as RunFile[])
        : api.getRunFiles(sel.id, selLib);
    loader
      .then((d) => {
        if (!cancelled) setFiles(d || []);
      })
      .catch((e) => {
        if (!cancelled) setError(e as Error);
      })
      .finally(() => {
        if (!cancelled) setFilesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [sel, selLib, source]);

  const togglePicked = (path: string) => {
    setPicked((prev) => (prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path]));
  };

  const pickFolder = async () => {
    if (window.ghostbackup?.openDirectory) {
      const p = await window.ghostbackup.openDirectory();
      if (p) setDest(p);
    }
  };

  const doRestore = async () => {
    if (!sel || !selLib) {
      setError("Select a backup and library first");
      return;
    }
    setRestoring(true);
    setResult(null);
    setError(null);
    setRestoreProgress(null);

    let timer: ReturnType<typeof setInterval> | null = null;
    let stopped = false;
    const pollProgress = async () => {
      try {
        const p = await api.restoreStatus();
        if (!stopped && p && p.active) setRestoreProgress(p);
      } catch {
        // Progress polling is best-effort. The restore request still reports the result.
      }
    };
    const stopPolling = () => {
      stopped = true;
      if (timer) {
        clearInterval(timer);
        timer = null;
      }
    };

    if (!dry) {
      await pollProgress();
      timer = setInterval(pollProgress, 500);
    }

    try {
      const payload = {
        run_id: sel.id,
        library: selLib,
        destination: original ? "" : dest,
        dry_run: dry,
        overwrite,
        use_original_path: original,
        ...(picked.length ? { paths: picked } : {}),
      };
      const r =
        source === "cloud"
          ? api.cloudRestore
            ? await api.cloudRestore(payload)
            : (() => {
                throw new Error("Cloud restore is not available");
              })()
          : await api.restore(payload);
      stopPolling();
      setResult(r);
    } catch (e) {
      setError(e as Error);
    } finally {
      stopPolling();
      setRestoring(false);
      setRestoreProgress(null);
    }
  };

  const snapshotSummary =
    sel?.snapshot_summary || sel?.folder_summary || sel?.library_summary || {};
  const libs = Object.keys(snapshotSummary);
  const isIncremental = sel?.full_backup === 0 || sel?.full_backup === false;
  const filteredFiles = fileSearch
    ? files.filter((f) => f.name.toLowerCase().includes(fileSearch.toLowerCase()))
    : files;
  const progressPct = Math.max(0, Math.min(100, Math.round(restoreProgress?.overall_pct || 0)));
  const progressCurrent = restoreProgress?.current_file || "";
  const progressHasBytes = !!restoreProgress?.bytes_done && !!restoreProgress?.bytes_total;

  return (
    <div className="flex flex-col gap-16">
      <div className="alert alert-warn">
        <span className="alert-icon" aria-label="Warning" role="img">
          <Icon name="alert" size={15} />
        </span>
        <span>
          {original
            ? "Restored files are written back to their original source locations. Existing files are skipped unless Replace existing files is on."
            : "Restored files are copied back to the path you choose below. Original source folders are not modified."}
        </span>
      </div>
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      <section className="card">
        <div className="card-head mb-12">
          <div className="card-title">Choose what to restore</div>
          <div className="flex items-center gap-8">
            <button
              type="button"
              className={`btn btn-sm ${source === "local" ? "btn-primary" : "btn-secondary"}`}
              aria-pressed={source === "local"}
              onClick={() => setSource("local")}
            >
              Local SSD
            </button>
            <button
              type="button"
              className={`btn btn-sm ${source === "cloud" ? "btn-primary" : "btn-secondary"}`}
              aria-label="Cloud restore"
              aria-pressed={source === "cloud"}
              disabled={!cloud?.available}
              title={
                cloud?.available
                  ? "Restore from offsite cloud backup"
                  : cloud?.reason || "Cloud restore is not configured"
              }
              onClick={() => setSource("cloud")}
            >
              Cloud
            </button>
            <span className="text-xs text-tertiary">
              {!loading && runs.length > 0
                ? `${runs.length} backups available`
                : "No backup selected"}
            </span>
          </div>
        </div>
        {source === "cloud" && (
          <div className="alert alert-warn mb-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              Cloud source selected. Files download directly from offsite storage and are decrypted
              on this PC before they are written to the destination.
            </span>
          </div>
        )}
        {sel && isIncremental && (
          <div className="alert alert-warn mb-12" role="note">
            <span className="alert-icon" aria-label="Note" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              Incremental backup. Restore includes the latest version of every file as of this
              backup, not only files changed in this run. Files deleted before this backup can also
              be restored.
            </span>
          </div>
        )}
        <div className="split">
          <div>
            <div className="split-title">Backup date</div>
            {loading ? (
              <LoadingState />
            ) : runs.length === 0 ? (
              <div className="empty">
                <div className="empty-icon">No backups to restore</div>
                {source === "cloud"
                  ? "No successful cloud backups yet"
                  : "No successful backups yet"}
              </div>
            ) : (
              <div className="scroll-panel">
                {runs.map((r) => (
                  <div
                    key={r.id}
                    className={`run-item ${sel?.id === r.id ? "selected" : ""}`}
                    onClick={() => selectRun(r)}
                    role="button"
                    tabIndex={0}
                    aria-pressed={sel?.id === r.id}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        selectRun(r);
                      }
                    }}
                  >
                    <div className="flex justify-between items-center mb-4">
                      <span className="semibold text-primary">
                        Run #{r.id} · {r.started_at?.slice(0, 10)}
                      </span>
                      <div className="flex items-center gap-8">
                        {r.full_backup !== undefined && r.full_backup !== null && (
                          <span className="text-xs text-tertiary">
                            {r.full_backup ? "Full" : "Incremental"}
                          </span>
                        )}
                        <StatusPill status={r.status} />
                      </div>
                    </div>
                    <div className="text-xs text-tertiary mono">
                      {r.full_backup === 0 || r.full_backup === false
                        ? `${r.files_transferred} changed`
                        : `${r.files_transferred} files`}{" "}
                      · {r.bytes_human}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div>
            <div className="split-title">Library{selLib ? `: ${selLib}` : ""}</div>
            {!sel ? (
              <div className="empty">
                <div className="empty-icon">No backup selected</div>
                Choose a backup date first
              </div>
            ) : loadingRun ? (
              <LoadingState />
            ) : libs.length === 0 ? (
              <div className="empty">No library data</div>
            ) : (
              <div className="panel-block">
                {libs.map((name) => (
                  <div
                    key={name}
                    className={`tree-item ${selLib === name ? "selected" : ""}`}
                    onClick={() => pickLib(name)}
                    role="button"
                    tabIndex={0}
                    aria-pressed={selLib === name}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        pickLib(name);
                      }
                    }}
                  >
                    <Icon name="folder" size={15} className="text-tertiary" />
                    <span className="flex-1 semibold text-primary">{name}</span>
                    <span className="text-xs text-tertiary mono">
                      {snapshotSummary[name]?.files_transferred || 0} files
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        {sel && selLib && (
          <div className="file-picker">
            <div className="card-head mb-12" style={{ marginTop: 16 }}>
              <div className="card-title">Files in {selLib}</div>
              <span className="text-xs text-tertiary">
                {picked.length
                  ? `${picked.length} selected`
                  : `Leave empty to restore the whole library (${files.length} files)`}
              </span>
            </div>
            <div className="log-search">
              <Icon name="search" size={14} />
              <input
                className="log-search-input"
                placeholder="Search files…"
                aria-label="Search files"
                value={fileSearch}
                onChange={(e) => setFileSearch(e.target.value)}
              />
            </div>
            {filesLoading ? (
              <LoadingState />
            ) : filteredFiles.length === 0 ? (
              <div className="empty">No files found</div>
            ) : (
              <div className="preview-list">
                {filteredFiles.map((f) => (
                  <label className="preview-row pick-row" key={f.original_path}>
                    <span className="flex items-center gap-8">
                      <input
                        type="checkbox"
                        checked={picked.includes(f.original_path)}
                        onChange={() => togglePicked(f.original_path)}
                      />
                      <span className="mono text-primary preview-name">{f.name}</span>
                    </span>
                    <span className="mono text-xs text-tertiary">
                      {f.size ? (f.size / 1048576).toFixed(2) + " MB" : ""}
                    </span>
                  </label>
                ))}
              </div>
            )}
          </div>
        )}
      </section>

      <section className="card">
        <div className="card-head">
          <div className="card-title">Restore Options</div>
        </div>

        <div className="panel-block">
          <div className="dry-run-row">
            <label className="toggle">
              <input
                type="checkbox"
                checked={original}
                aria-label="Restore to original locations"
                onChange={(e) => {
                  setOriginal(e.target.checked);
                  setResult(null);
                }}
              />
              <span className="toggle-track" />
              <span className="toggle-thumb" />
            </label>
            <div>
              <div className="text-primary semibold">
                Restore to original locations{" "}
                <span className={original ? "text-amber" : "text-tertiary"}>
                  {original ? "(on)" : "(off)"}
                </span>
              </div>
              <div className="text-xs text-tertiary">
                {original
                  ? "Each file goes back to the source path recorded at backup time."
                  : "Files go to the destination path below."}
              </div>
            </div>
          </div>
        </div>

        <div className="panel-block grid-2" style={{ gap: 16 }}>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="restore-dest">
              Destination path
            </label>
            <div className="flex gap-8">
              <input
                id="restore-dest"
                className="fi flex-1 mono"
                value={original ? "Original source locations" : dest}
                onChange={(e) => setDest(e.target.value)}
                disabled={original}
              />
              <button className="btn btn-secondary btn-sm" onClick={pickFolder} disabled={original}>
                Browse
              </button>
            </div>
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="restore-lib">
              Selected library
            </label>
            <input id="restore-lib" className="fi" value={selLib || "None selected"} readOnly />
          </div>
        </div>

        <div className="dry-run-row">
          <label className="toggle">
            <input
              type="checkbox"
              checked={dry}
              aria-label="Dry-run mode"
              onChange={(e) => {
                setDry(e.target.checked);
                setResult(null);
              }}
            />
            <span className="toggle-track" />
            <span className="toggle-thumb" />
          </label>
          <div>
            <div className="text-primary semibold">
              Dry-run mode{" "}
              <span className={dry ? "text-green" : "text-red"}>
                {dry ? "(enabled)" : "(disabled)"}
              </span>
            </div>
            <div className="text-xs text-tertiary">
              {dry
                ? "Preview only. No files will be written."
                : "Files will be written to the destination path."}
            </div>
          </div>
        </div>

        {!dry && (
          <div className="alert alert-warn mb-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              Dry-run is off. Files will be written to{" "}
              <strong>{original ? "their original source locations" : dest}</strong>. Files that
              already exist there are skipped unless you allow replacing them.
            </span>
          </div>
        )}

        {!dry && (
          <div className="dry-run-row">
            <label className="toggle">
              <input
                type="checkbox"
                checked={overwrite}
                aria-label="Replace existing files"
                onChange={(e) => {
                  setOverwrite(e.target.checked);
                  setResult(null);
                }}
              />
              <span className="toggle-track" />
              <span className="toggle-thumb" />
            </label>
            <div>
              <div className="text-primary semibold">
                Replace existing files{" "}
                <span className={overwrite ? "text-red" : "text-tertiary"}>
                  {overwrite ? "(on)" : "(off)"}
                </span>
              </div>
              <div className="text-xs text-tertiary">
                {overwrite
                  ? "Files already at the destination will be overwritten."
                  : "Files already at the destination are left untouched."}
              </div>
            </div>
          </div>
        )}

        {result && (
          <div className="restore-result">
            <div className="alert alert-ok">
              <span className="alert-icon" aria-label="Success" role="img">
                <Icon name="check" size={15} />
              </span>
              <span>
                {result.dry_run
                  ? `Dry-run complete. ${result.files_to_restore} files would be restored to ${result.destination}`
                  : `Restore complete. ${result.files_count} files written to ${result.destination}`}
                {!result.dry_run &&
                  !!result.files_skipped &&
                  ` ${result.files_skipped} skipped, already at the destination.`}
              </span>
            </div>
            {result.dry_run && !!result.existing_files && (
              <div className="alert alert-warn">
                <span className="alert-icon" aria-label="Warning" role="img">
                  <Icon name="alert" size={15} />
                </span>
                <span>
                  {result.existing_files} of these files already exist at the destination. They will
                  be left untouched unless you turn on Replace existing files.
                </span>
              </div>
            )}
            {result.dry_run && result.files && result.files.length > 0 && (
              <div className="preview-list">
                {result.files.map((f, i) => (
                  <div className="preview-row" key={i}>
                    <span className="mono text-primary preview-name">{f.name}</span>
                    <span className="mono text-xs text-tertiary">
                      {f.size > 0 ? (f.size / 1048576).toFixed(2) + " MB" : "0 MB"}
                      {f.exists ? " · already on disk" : ""}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {restoring && !dry && (
          <div className="restore-progress" data-testid="restore-progress" aria-live="polite">
            <div className="restore-progress-head">
              <span className="semibold text-primary">
                {progressPct > 0 ? `Restoring files ${progressPct}%` : "Restoring files…"}
              </span>
              {progressHasBytes && (
                <span className="mono text-xs text-tertiary">
                  {formatBytes(restoreProgress?.bytes_done)} /{" "}
                  {formatBytes(restoreProgress?.bytes_total)}
                </span>
              )}
            </div>
            <div className={`prog-track ${progressPct > 0 ? "" : "is-indeterminate"}`}>
              <div
                className={`prog-fill ${progressPct >= 100 ? "success" : "is-active"}`}
                style={{ width: progressPct > 0 ? `${progressPct}%` : "35%" }}
              />
            </div>
            {progressCurrent && (
              <div
                className="mono text-xs text-tertiary restore-current-file"
                title={progressCurrent}
              >
                {progressCurrent}
              </div>
            )}
          </div>
        )}

        <div className="restore-actions">
          <button
            className={`btn ${dry ? "btn-secondary" : "btn-primary"}`}
            onClick={doRestore}
            disabled={restoring || !sel || !selLib || (!original && !dest.trim())}
          >
            {restoring
              ? dry
                ? "Running…"
                : "Restoring…"
              : dry
                ? "Run Dry-Run Preview"
                : "Restore Files"}
          </button>
        </div>
      </section>
    </div>
  );
}
