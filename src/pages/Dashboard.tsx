import { useState, useEffect, useCallback } from "react";
import api from "../api-client";
import StatusPill from "../components/StatusPill";
import SsdGauge from "../components/SsdGauge";
import Heatmap from "../components/Heatmap";
import Countdown from "../components/Countdown";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type { DashboardData } from "../types";

export default function Dashboard() {
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);
  const [verifyBusy, setVerifyBusy] = useState(false);
  const [verifyMsg, setVerifyMsg] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const d = await api.dashboard();
      setData(d);
      setError(null);
    } catch (e) {
      setError(e as Error);
    } finally {
      setLoading(false);
    }
  }, []);

  const activeRunning =
    data?.active_run?.status === "running" || data?.active_run?.status === "cancelling";

  useEffect(() => {
    load();
    const id = setInterval(load, 15000);
    return () => clearInterval(id);
  }, [load]);

  useEffect(() => {
    if (!activeRunning) return;
    const id = setInterval(load, 1000);
    return () => clearInterval(id);
  }, [activeRunning, load]);

  const runVerify = async () => {
    setVerifyBusy(true);
    setVerifyMsg(null);
    try {
      const r = await api.verifyBackups();
      setVerifyMsg(
        `Verified ${r.verified} files` +
          (r.failed ? `, ${r.failed} failed` : "") +
          (r.missing ? `, ${r.missing} missing` : "") +
          "."
      );
      load();
    } catch (e) {
      setVerifyMsg(`Verification failed: ${(e as Error).message}`);
    } finally {
      setVerifyBusy(false);
    }
  };

  if (loading) return <LoadingState />;

  const runs = data?.runs || [];
  const last = data?.last_run;
  const storage = data?.ssd_storage || { status: "unknown", used_gb: 0, total_gb: 100 };
  const active = data?.active_run;
  const libs = last?.folder_summary || {};
  const schedule = data?.schedule || {};
  const protection = data?.protection;
  const lastVerify = protection?.last_verify;
  const verifyOk = !!lastVerify && lastVerify.failed === 0 && lastVerify.missing === 0;

  const successes = runs.filter((r) => r.status === "success").length;
  const successRate = runs.length ? Math.round((successes / runs.length) * 100) : null;

  const facts = [
    {
      label: "Files last run",
      value: last?.files_transferred ?? "—",
      sub: last?.started_at?.slice(0, 10) || "No runs yet",
    },
    {
      label: "Data transferred",
      value: last?.bytes_human ?? "—",
      sub: "Last backup",
    },
    {
      label: "30-day success",
      value: successRate === null ? "—" : `${successRate}%`,
      sub: runs.length ? `${successes} of ${runs.length} runs` : "No runs yet",
    },
    {
      label: "Last run duration",
      value: last?.duration_human ?? "—",
      sub: last ? <StatusPill status={last.status} /> : "No data",
    },
  ];

  const activeBusy = active?.status === "running" || active?.status === "cancelling";
  const activePhase = active?.phase || "";
  const activeScanning =
    activeBusy &&
    (activePhase === "preparing" || activePhase === "scanning") &&
    !active?.overall_pct;
  const activePct = active?.overall_pct || 0;
  const activeLabel =
    active?.status === "cancelling"
      ? "Cancelling backup"
      : activeScanning
        ? "Scanning files"
        : "Backup in progress";
  const activeMeta = activeScanning
    ? active?.current_file || "Checking source folders…"
    : active?.current_file
      ? `Copying ${active.current_file}`
      : `${active?.files_transferred ?? 0} files`;

  return (
    <div className="flex flex-col gap-16">
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      {last?.status === "interrupted" && (
        <div className="alert alert-warn" role="status">
          <span className="alert-icon">
            <Icon name="alert" size={15} />
          </span>
          <div>
            <strong>Last backup was interrupted.</strong> GhostBackup closed before run #{last.id}{" "}
            finished. This run cannot be restored. Start a new backup when ready.
          </div>
        </div>
      )}

      {activeBusy && (
        <section className="run-band" aria-live="polite">
          <div className="run-band-head">
            <span className="run-band-state">
              <span className="run-band-pulse" />
              {activeLabel}
            </span>
            <span className="mono run-band-pct">
              {activeScanning ? "Scanning" : `${activePct.toFixed(0)}%`}
            </span>
            <span className="run-band-meta mono run-current-file" title={activeMeta}>
              {activeMeta}
            </span>
          </div>
          <div className={`prog-track ${activeScanning ? "is-indeterminate" : ""}`}>
            <div
              className="prog-fill is-active"
              style={{ width: activeScanning ? "35%" : `${activePct}%` }}
            />
          </div>
        </section>
      )}

      <section className="register" aria-label="Last backup summary">
        {facts.map((f) => (
          <div className="register-cell" key={f.label}>
            <div className="register-label">{f.label}</div>
            <div className="register-value">{f.value}</div>
            <div className="register-sub">{f.sub}</div>
          </div>
        ))}
        <div className="register-cell">
          <div className="register-label">Next scheduled run</div>
          <Countdown
            nextRun={data?.next_run}
            scheduleLabel={schedule.label}
            scheduleTime={schedule.time}
            timezone={schedule.timezone}
          />
        </div>
      </section>

      <div className="card" data-testid="protection-card">
        <div className="card-head">
          <div className="card-title">
            Protection<span className="card-title-note">at a glance</span>
          </div>
          <button className="btn btn-secondary btn-sm" onClick={runVerify} disabled={verifyBusy}>
            {verifyBusy ? "Verifying…" : "Verify now"}
          </button>
        </div>
        <div className="panel-block">
          {verifyMsg && (
            <div
              className={`alert ${verifyMsg.startsWith("Verification failed") ? "alert-warn" : "alert-ok"} mb-12`}
            >
              <span className="alert-icon" aria-label="Result" role="img">
                <Icon
                  name={verifyMsg.startsWith("Verification failed") ? "alert" : "check"}
                  size={15}
                />
              </span>
              <span>{verifyMsg}</span>
            </div>
          )}
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))",
              gap: 12,
            }}
          >
            <div className="register-cell">
              <div className="register-label">Encryption</div>
              <div className="register-sub">
                {protection ? (
                  protection.encryption_enabled ? (
                    <span className="pill pill-success">AES-256-GCM on</span>
                  ) : (
                    <span className="pill pill-failed">Encryption off</span>
                  )
                ) : (
                  "—"
                )}
              </div>
            </div>
            <div className="register-cell">
              <div className="register-label">Open files (VSS)</div>
              <div className="register-sub">
                {protection?.vss ? (
                  !protection.vss.enabled ? (
                    <span className="pill pill-idle">Snapshot off</span>
                  ) : protection.vss.available ? (
                    <span className="pill pill-success" title={protection.vss.reason}>
                      Service installed
                    </span>
                  ) : protection.vss.supported ? (
                    <span className="pill pill-partial" title={protection.vss.reason}>
                      Service not installed
                    </span>
                  ) : (
                    <span className="pill pill-idle">Windows only</span>
                  )
                ) : (
                  "—"
                )}
              </div>
            </div>
            <div className="register-cell">
              <div className="register-label">Last verification</div>
              <div className="register-sub mono text-primary">
                {lastVerify ? lastVerify.ran_at.slice(0, 16).replace("T", " ") : "Not run yet"}
              </div>
              {lastVerify && (
                <div className="register-label">
                  {verifyOk
                    ? `${lastVerify.verified} files OK`
                    : `${lastVerify.failed} failed · ${lastVerify.missing} missing`}
                </div>
              )}
            </div>
            <div className="register-cell">
              <div className="register-label">Last restore drill</div>
              <div className="register-sub mono text-primary">
                {protection?.last_drill
                  ? protection.last_drill.slice(0, 16).replace("T", " ")
                  : "No drill recorded"}
              </div>
            </div>
            <div className="register-cell">
              <div className="register-label">Retention</div>
              <div className="register-sub text-primary">
                {protection?.retention
                  ? `Daily ${protection.retention.daily_days} d · Weekly ${protection.retention.weekly_days} d`
                  : "—"}
              </div>
              <div className="register-label">
                {protection?.retention?.auto_prune === false ? "Auto-prune off" : "Auto-prune on"}
                {protection?.secondary_ssd ? " · Second SSD copy on" : ""}
              </div>
            </div>
          </div>
        </div>
      </div>

      <div className="grid-2">
        <div className="card dash-history">
          <div className="card-head">
            <div className="card-title">
              Run history<span className="card-title-note">last 30 days</span>
            </div>
            <div className="hm-legend">
              <span>
                <span className="hm-swatch" style={{ background: "var(--ok)" }} />
                Success
              </span>
              <span>
                <span className="hm-swatch" style={{ background: "var(--warn)" }} />
                Partial
              </span>
              <span>
                <span className="hm-swatch" style={{ background: "var(--bad)" }} />
                Failed
              </span>
            </div>
          </div>

          {runs.length > 0 ? (
            <div className="panel-block">
              <Heatmap runs={runs} />
            </div>
          ) : (
            <div className="empty">
              <div className="empty-icon">No backup runs yet</div>
              Run a backup to start the register
            </div>
          )}

          <div className="register register-inset">
            <div className="register-cell">
              <div className="register-label">Last run</div>
              <div className="register-sub mono text-primary">
                {last?.started_at?.slice(0, 16).replace("T", " ") || "Never"}
              </div>
            </div>
            <div className="register-cell">
              <div className="register-label">Status</div>
              <div className="register-sub">{last ? <StatusPill status={last.status} /> : "—"}</div>
            </div>
            <div className="register-cell">
              <div className="register-label">Files</div>
              <div className="register-sub mono text-primary">{last?.files_transferred ?? "—"}</div>
            </div>
          </div>
        </div>

        <div className="card">
          <div className="card-head">
            <div className="card-title">SSD storage</div>
            {storage.status === "disconnected" && (
              <span className="pill pill-failed">Disconnected</span>
            )}
            {storage.status === "ok" && <span className="pill pill-success">Mounted</span>}
          </div>
          <div className="panel-block">
            <SsdGauge used={storage.used_gb || 0} total={storage.total_gb || 100} />
            <div className="capacity-legend">
              <span>{storage.available_gb?.toFixed(1) || "—"} GB free</span>
              <span className="mono">{storage.used_gb?.toFixed(1) || "0.0"} GB used</span>
            </div>
            {storage.path && <div className="path-line mono">{storage.path}</div>}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-head">
          <div className="card-title">
            Folder status<span className="card-title-note">last run</span>
          </div>
        </div>
        {Object.keys(libs).length === 0 ? (
          <div className="empty">
            <div className="empty-icon">No folders recorded</div>
            Run a backup to see folder status
          </div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Source folder</th>
                <th>Status</th>
                <th className="num">Files</th>
                <th className="num">Errors</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(libs).map(([name, lib]) => (
                <tr key={name}>
                  <td className="text-primary semibold">{name}</td>
                  <td>
                    <StatusPill status={lib.status} />
                  </td>
                  <td className="mono num">{lib.files_transferred || 0}</td>
                  <td
                    className="mono num"
                    style={{ color: lib.files_failed ? "var(--bad)" : "var(--ink-3)" }}
                  >
                    {lib.files_failed || 0}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
