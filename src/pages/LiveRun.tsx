import { useState, useEffect, useCallback, useRef } from "react";
import api from "../api-client";
import StatusPill from "../components/StatusPill";
import ErrBanner from "../components/ErrBanner";
import Icon from "../components/Icon";
import type { RunStatus } from "../types";

/** Written volume, sized to the unit where the number is readable at a glance. */
function humanBytes(bytes?: number): string {
  if (!bytes) return "—";
  const gb = bytes / 1024 ** 3;
  if (gb >= 1) return `${gb.toFixed(2)} GB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

export default function LiveRun() {
  const [status, setStatus] = useState<RunStatus | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);

  const poll = useCallback(async () => {
    try {
      const s = await api.runStatus();
      setStatus(s);
      setError(null);
    } catch (e) {
      setError(e as Error);
    }
  }, []);

  const intervalRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const delayRef = useRef(5000);

  useEffect(() => {
    delayRef.current =
      status?.status === "running" || status?.status === "cancelling" ? 1000 : 5000;
  }, [status?.status]);

  useEffect(() => {
    poll();
    const tick = () => {
      poll();
      intervalRef.current = setTimeout(tick, delayRef.current);
    };
    intervalRef.current = setTimeout(tick, delayRef.current);
    return () => {
      if (intervalRef.current) clearTimeout(intervalRef.current);
    };
  }, [poll]);

  const startRun = async (full = false) => {
    setStarting(true);
    setError(null);
    try {
      await api.startRun({ full });
      await poll();
    } catch (e) {
      setError(e as Error);
    } finally {
      setStarting(false);
    }
  };

  const stopRun = async () => {
    setStopping(true);
    try {
      await api.stopRun();
      await poll();
    } catch (e) {
      setError(e as Error);
    } finally {
      setStopping(false);
    }
  };

  const isRunning = status?.status === "running";
  const isCancelling = status?.status === "cancelling";
  const isActive = isRunning || isCancelling;
  const pct = status?.overall_pct || 0;
  const phase = status?.phase || "";
  const currentFile = status?.current_file || "";
  const scanning = phase === "preparing" || phase === "scanning";
  const isScanning = isActive && pct === 0 && scanning;
  const liveBytes =
    typeof status?.bytes_done === "number" && status.bytes_done > 0
      ? status.bytes_done
      : status?.bytes_transferred;
  const feed = status?.feed || [];
  const libs = status?.libraries || {};

  const elapsed = (() => {
    if (!status?.started_at || !isActive) return null;
    const raw = status.started_at.replace(/\+00:00$/, "Z");
    const utcStr = raw.endsWith("Z") ? raw : raw + "Z";
    const s = Math.floor((Date.now() - new Date(utcStr).getTime()) / 1000);
    if (s < 0) return null;
    return `${Math.floor(s / 60)}m ${s % 60}s elapsed`;
  })();

  const stats = [
    { label: "Files Transferred", value: status?.files_transferred ?? "—" },
    { label: "Files Failed", value: status?.files_failed ?? "—" },
    { label: "Data Written", value: humanBytes(liveBytes) },
    { label: "Run Status", value: <StatusPill status={status?.status || "idle"} /> },
  ];

  const emptyFeed = !isActive
    ? { title: "No files yet", sub: "Awaiting backup activity…" }
    : scanning
      ? {
          title: "Scanning source folders",
          sub: currentFile || "Looking for changed files…",
        }
      : {
          title: "Copying files",
          sub: currentFile ? `Copying ${currentFile}…` : "Finishing backup…",
        };

  return (
    <div className="flex flex-col gap-16">
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      <section className="card run-head">
        <div className="run-head-top">
          <div className="run-head-main">
            <div className="card-title" style={{ marginBottom: 8 }}>
              Overall Progress
            </div>
            {isScanning ? (
              <div className="run-figure run-figure-scanning">Scanning</div>
            ) : (
              <div className="run-figure">
                {pct.toFixed(0)}
                <span className="run-figure-unit">%</span>
              </div>
            )}
            <div className="run-head-meta">
              <StatusPill status={status?.status || "idle"} />
              {elapsed && <span className="mono text-xs text-tertiary">{elapsed}</span>}
              {isActive && (
                <span className="mono text-xs text-tertiary">
                  {status.files_transferred} transferred
                  {status.files_failed > 0 ? (
                    <span className="text-red"> · {status.files_failed} errors</span>
                  ) : (
                    " · 0 errors"
                  )}
                </span>
              )}
              {isActive && scanning && (
                <span
                  className="mono text-xs text-tertiary run-current-file"
                  title={currentFile || "Scanning source folders"}
                >
                  {currentFile || "Scanning source folders…"}
                </span>
              )}
              {isActive && !scanning && currentFile && (
                <span className="mono text-xs text-tertiary run-current-file" title={currentFile}>
                  Copying {currentFile}…
                </span>
              )}
            </div>
          </div>

          <div className="run-actions">
            {!isActive ? (
              <>
                <button
                  className="btn btn-primary"
                  onClick={() => startRun(false)}
                  disabled={starting}
                >
                  {starting ? (
                    "Starting…"
                  ) : (
                    <>
                      <Icon name="play" size={12} />
                      Run Incremental
                    </>
                  )}
                </button>
                <button
                  className="btn btn-secondary"
                  onClick={() => startRun(true)}
                  disabled={starting}
                >
                  Run Full Backup
                </button>
              </>
            ) : (
              <button
                className="btn btn-danger"
                onClick={stopRun}
                disabled={stopping || isCancelling}
              >
                {isCancelling ? "Cancelling…" : stopping ? "Stopping…" : "Stop"}
              </button>
            )}
          </div>
        </div>

        <div className={`prog-track prog-track-lg ${isScanning ? "is-indeterminate" : ""}`}>
          <div
            className={`prog-fill ${isActive ? "is-active" : ""}`}
            style={{ width: isScanning ? "35%" : `${pct}%` }}
          />
        </div>
      </section>

      <div className="grid-2">
        <div className="card">
          <div className="card-head">
            <div className="card-title">Per-library progress</div>
          </div>
          {Object.keys(libs).length === 0 ? (
            <div className="empty">
              <div className="empty-icon">Nothing queued</div>
              Start a backup run
            </div>
          ) : (
            <div className="panel-block">
              {Object.entries(libs).map(([name, lib]) => {
                const libScanning = isActive && lib.phase === "scanning";
                const libIndeterminate = libScanning && !lib.pct;
                return (
                  <div className="lib-row" key={name}>
                    <div className="lib-row-head">
                      <span className="lib-row-name">{name}</span>
                      <span className="mono text-xs text-tertiary">
                        {libScanning ? "Scanning…" : `${lib.pct || 0}%`}
                      </span>
                    </div>
                    <div className={`prog-track ${libIndeterminate ? "is-indeterminate" : ""}`}>
                      <div
                        className={`prog-fill ${lib.pct === 100 ? "success" : isActive ? "is-active" : ""}`}
                        style={{
                          width: libIndeterminate ? "35%" : `${lib.pct || 0}%`,
                        }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="card">
          <div className="card-head">
            <div className="card-title">Live statistics</div>
          </div>
          <div>
            {stats.map((s) => (
              <div key={s.label} className="stat-row">
                <span className="text-secondary text-sm">{s.label}</span>
                <span className="stat-row-value mono">{s.value}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-head">
          <div className="card-title">Live File Feed</div>
          {isRunning && <span className="pill pill-running">Streaming</span>}
        </div>
        <div className="scroll-panel">
          {feed.length === 0 ? (
            <div className="empty">
              <div className="empty-icon">{emptyFeed.title}</div>
              {emptyFeed.sub}
            </div>
          ) : (
            feed.map((f, i) => (
              <div className="feed-item" key={i}>
                <span className="mono text-xs text-tertiary" style={{ width: 52 }}>
                  {f.time}
                </span>
                <span className="feed-mark">
                  <Icon name="check" size={12} />
                </span>
                <span className="feed-file mono">{f.file}</span>
                <span className="mono text-xs text-tertiary">{f.size_mb} MB</span>
                <span className="text-xs text-tertiary feed-lib">{f.library}</span>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
