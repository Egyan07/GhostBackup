import { useCallback, useEffect, useState, type FormEvent } from "react";
import api from "../api-client";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type { FileVersion, RestoreResult, VersionedFile } from "../types";

function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = n;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(index === 0 || value >= 10 ? 0 : 1)} ${units[index]}`;
}

function formatWhen(value?: string | null): string {
  if (!value) return "";
  return value.slice(0, 19).replace("T", " ");
}

export default function VersionHistory() {
  const [files, setFiles] = useState<VersionedFile[]>([]);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState<VersionedFile | null>(null);
  const [versions, setVersions] = useState<FileVersion[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);
  const [selectedVersion, setSelectedVersion] = useState<FileVersion | null>(null);
  const [error, setError] = useState<Error | string | null>(null);
  const [dest, setDest] = useState(
    navigator.platform?.startsWith("Win") ? "C:\\GhostBackup\\Restore" : "/tmp/GhostBackup/Restore"
  );
  const [original, setOriginal] = useState(false);
  const [overwrite, setOverwrite] = useState(false);
  const [dry, setDry] = useState(true);
  const [restoring, setRestoring] = useState(false);
  const [result, setResult] = useState<RestoreResult | null>(null);

  const openFile = useCallback(async (file: VersionedFile) => {
    setSelected(file);
    setVersions([]);
    setSelectedVersion(null);
    setResult(null);
    setError(null);
    setVersionsLoading(true);
    try {
      const rows = await api.getVersionHistory(file.source_label, file.original_path);
      setVersions(rows || []);
      setSelectedVersion(rows?.[0] || null);
    } catch (e) {
      setError(e as Error);
    } finally {
      setVersionsLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .getVersions({ search: query.trim() || undefined, limit: 200 })
      .then((rows) => {
        if (cancelled) return;
        const next = rows || [];
        setFiles(next);
        if (next[0]) {
          void openFile(next[0]);
        } else {
          setSelected(null);
          setVersions([]);
          setSelectedVersion(null);
        }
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
  }, [query, openFile]);

  const submitSearch = (e: FormEvent) => {
    e.preventDefault();
    setQuery(search);
  };

  const pickFolder = async () => {
    if (window.ghostbackup?.openDirectory) {
      const p = await window.ghostbackup.openDirectory();
      if (p) setDest(p);
    }
  };

  const restore = async () => {
    if (!selected || !selectedVersion) return;
    setRestoring(true);
    setResult(null);
    setError(null);
    try {
      const r = await api.restore({
        run_id: selectedVersion.run_id,
        library: selectedVersion.source_label,
        destination: original ? "" : dest,
        dry_run: dry,
        overwrite,
        use_original_path: original,
        paths: [selectedVersion.original_path],
      });
      setResult(r);
    } catch (e) {
      setError(e as Error);
    } finally {
      setRestoring(false);
    }
  };

  return (
    <div className="flex flex-col gap-16">
      <div className="alert alert-info">
        <span className="alert-icon" aria-label="Information" role="img">
          <Icon name="history" size={15} />
        </span>
        <span>
          Every changed backup run saves a new file version. Shared blocks are stored once in the
          encrypted chunk store, so old versions take little extra space.
        </span>
      </div>
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      <section className="card">
        <div className="card-head mb-12">
          <div className="card-title">File versions</div>
          <span className="text-xs text-tertiary">
            {!loading ? `${files.length} files` : "Loading"}
          </span>
        </div>
        <div className="text-sm text-secondary mb-12 measure">
          Search for a file, pick a saved version, then restore it to its original location or a
          folder you choose.
        </div>
        <form className="log-search" onSubmit={submitSearch}>
          <Icon name="search" size={14} />
          <input
            className="log-search-input"
            placeholder="Search by file name or path"
            aria-label="Search versioned files"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <button className="btn btn-secondary btn-sm" type="submit">
            Search
          </button>
        </form>

        <div className="split" style={{ marginTop: 12 }}>
          <div>
            <div className="split-title">Files</div>
            {loading ? (
              <LoadingState />
            ) : files.length === 0 ? (
              <div className="empty">
                <div className="empty-icon">No file versions yet</div>
                Run a backup to start version history
              </div>
            ) : (
              <div className="scroll-panel">
                {files.map((file) => (
                  <div
                    key={`${file.source_label}:${file.original_path}`}
                    className={`run-item ${selected?.file_id === file.file_id ? "selected" : ""}`}
                    onClick={() => void openFile(file)}
                    role="button"
                    tabIndex={0}
                    aria-pressed={selected?.file_id === file.file_id}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        void openFile(file);
                      }
                    }}
                  >
                    <div className="flex justify-between items-center mb-4">
                      <span className="semibold text-primary preview-name">{file.name}</span>
                      <span className="text-xs text-tertiary mono">
                        {file.version_count} {file.version_count === 1 ? "version" : "versions"}
                      </span>
                    </div>
                    <div className="text-xs text-tertiary mono">
                      {file.source_label} · {formatBytes(file.size)} ·{" "}
                      {formatWhen(file.backed_up_at).slice(0, 10)}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div>
            <div className="split-title">
              {selected ? `Versions: ${selected.name}` : "Versions"}
            </div>
            {!selected ? (
              <div className="empty">Select a file to see its saved versions</div>
            ) : versionsLoading ? (
              <LoadingState />
            ) : versions.length === 0 ? (
              <div className="empty">No saved versions for this file</div>
            ) : (
              <div className="scroll-panel">
                {versions.map((version, index) => (
                  <div
                    key={version.file_id}
                    className={`run-item ${selectedVersion?.file_id === version.file_id ? "selected" : ""}`}
                    onClick={() => {
                      setSelectedVersion(version);
                      setResult(null);
                    }}
                    role="button"
                    tabIndex={0}
                    aria-pressed={selectedVersion?.file_id === version.file_id}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setSelectedVersion(version);
                        setResult(null);
                      }
                    }}
                  >
                    <div className="flex justify-between items-center mb-4">
                      <span className="semibold text-primary">
                        {formatWhen(version.backed_up_at)}
                      </span>
                      {index === 0 ? (
                        <span className="pill pill-success">Latest</span>
                      ) : (
                        <span className="text-xs text-tertiary mono">Run #{version.run_id}</span>
                      )}
                    </div>
                    <div className="text-xs text-tertiary mono">
                      {formatBytes(version.size)} · {version.source_label}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </section>

      {selected && selectedVersion && (
        <section className="card">
          <div className="card-head mb-12">
            <div className="card-title">Restore version</div>
            <span className="text-xs text-tertiary mono">{selected.name}</span>
          </div>
          <div className="panel-block text-sm text-secondary">
            <div className="mono text-primary">{selected.original_path}</div>
            <div className="text-xs text-tertiary mt-4">
              Library: {selected.source_label} · Version from{" "}
              {formatWhen(selectedVersion.backed_up_at)} · {formatBytes(selectedVersion.size)}
            </div>
          </div>

          <div className="panel-block">
            <div className="dry-run-row">
              <label className="toggle">
                <input
                  type="checkbox"
                  checked={original}
                  aria-label="Restore to original location"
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
                  Restore to original location{" "}
                  <span className={original ? "text-amber" : "text-tertiary"}>
                    {original ? "(on)" : "(off)"}
                  </span>
                </div>
                <div className="text-xs text-tertiary">
                  {original
                    ? "The file goes back to the source path recorded at backup time."
                    : "The file goes to the destination path below."}
                </div>
              </div>
            </div>
          </div>

          <div className="panel-block grid-2" style={{ gap: 16 }}>
            <div className="fg" style={{ marginBottom: 0 }}>
              <label className="input-label" htmlFor="version-dest">
                Destination path
              </label>
              <div className="flex gap-8">
                <input
                  id="version-dest"
                  className="fi flex-1 mono"
                  value={original ? "Original source location" : dest}
                  onChange={(e) => setDest(e.target.value)}
                  disabled={original}
                />
                <button
                  className="btn btn-secondary btn-sm"
                  onClick={pickFolder}
                  disabled={original}
                >
                  Browse
                </button>
              </div>
            </div>
            <div className="fg" style={{ marginBottom: 0 }}>
              <label className="input-label" htmlFor="version-source">
                Source file
              </label>
              <input
                id="version-source"
                className="fi mono"
                value={selected.original_path}
                readOnly
              />
            </div>
          </div>

          <div className="panel-block">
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
                    : "The selected version will be written to the destination."}
                </div>
              </div>
            </div>
          </div>

          {!dry && (
            <div className="dry-run-row">
              <label className="toggle">
                <input
                  type="checkbox"
                  checked={overwrite}
                  aria-label="Replace existing file"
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
                  Replace existing file{" "}
                  <span className={overwrite ? "text-red" : "text-tertiary"}>
                    {overwrite ? "(on)" : "(off)"}
                  </span>
                </div>
                <div className="text-xs text-tertiary">
                  {overwrite
                    ? "A file already at the destination will be overwritten."
                    : "A file already at the destination is left untouched."}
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
            </div>
          )}

          <div className="flex gap-10 items-center mt-12">
            <button className="btn btn-primary" onClick={restore} disabled={restoring}>
              {restoring ? "Working…" : dry ? "Preview restore" : "Restore this version"}
            </button>
            {dry && (
              <span className="text-xs text-tertiary">
                Turn off dry-run mode to write the file.
              </span>
            )}
          </div>
        </section>
      )}
    </div>
  );
}
