import { useEffect, useState } from "react";
import api from "../api-client";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type { DrillRecord, DrillStatus } from "../types";

function formatWhen(value?: string | null): string {
  if (!value) return "—";
  return value.slice(0, 19).replace("T", " ");
}

function formatDuration(seconds?: number): string {
  const value = Math.max(0, Math.round(seconds || 0));
  if (value < 60) return `${value}s`;
  const minutes = Math.floor(value / 60);
  return `${minutes}m ${value % 60}s`;
}

function firstError(record: DrillRecord): string {
  const errors = record.details?.errors || [];
  const first = errors[0];
  if (!first) return "";
  return `${first.file || "file"}: ${first.error || "failed"}`;
}

export default function RestoreDrills() {
  const [status, setStatus] = useState<DrillStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [reportMsg, setReportMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [intervalDays, setIntervalDays] = useState("30");
  const [filesCount, setFilesCount] = useState("3");
  const [emailReport, setEmailReport] = useState(true);

  const applyStatus = (next: DrillStatus) => {
    setStatus(next);
    if (next.enabled !== undefined) setEnabled(Boolean(next.enabled));
    if (next.interval_days !== undefined) setIntervalDays(String(next.interval_days));
    if (next.files_count !== undefined) setFilesCount(String(next.files_count));
    if (next.email_report !== undefined) setEmailReport(Boolean(next.email_report));
  };

  const refresh = () =>
    api
      .drillStatus()
      .then((next) => {
        applyStatus(next);
        return next;
      })
      .catch((e) => {
        setError(e as Error);
        return null;
      });

  useEffect(() => {
    refresh().finally(() => setLoading(false));
  }, []);

  const running = Boolean(status?.running || status?.state?.running);

  useEffect(() => {
    if (!running) return;
    const id = setInterval(() => {
      api
        .drillStatus()
        .then(applyStatus)
        .catch(() => undefined);
    }, 1500);
    return () => clearInterval(id);
  }, [running]);

  const saveSettings = async () => {
    const interval = Number(intervalDays);
    const count = Number(filesCount);
    if (!Number.isInteger(interval) || interval < 1 || interval > 365) {
      setError(new Error("Interval must be a whole number from 1 to 365 days."));
      return;
    }
    if (!Number.isInteger(count) || count < 1 || count > 50) {
      setError(new Error("Files per drill must be a whole number from 1 to 50."));
      return;
    }
    setBusy("settings");
    setError(null);
    setMessage(null);
    try {
      await api.updateConfig({
        drill_enabled: enabled,
        drill_interval_days: interval,
        drill_files_count: count,
        drill_email_report: emailReport,
      });
      setMessage("Drill settings saved.");
      await refresh();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(null);
    }
  };

  const runNow = async () => {
    setBusy("run");
    setError(null);
    setMessage(null);
    try {
      const count = Number(filesCount);
      const res = await api.runDrill(
        Number.isInteger(count) && count >= 1 && count <= 50 ? { files_count: count } : {}
      );
      setMessage(res.message || "Restore drill started.");
      await refresh();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(null);
    }
  };

  const downloadReport = async () => {
    setBusy("report");
    setError(null);
    setReportMsg(null);
    try {
      const html = await api.drillReportHtml();
      const defaultName = `GhostBackup Restore Drill Report ${new Date()
        .toISOString()
        .slice(0, 10)}.pdf`;
      if (window.ghostbackup?.saveReportPdf) {
        const res = await window.ghostbackup.saveReportPdf(html, defaultName);
        if (res?.path) setReportMsg(`Report saved to ${res.path}`);
        else if (res?.error) setError(new Error(res.error));
      } else {
        const w = window.open("", "_blank");
        if (!w) throw new Error("Could not open a print window");
        w.document.write(html);
        w.document.close();
        w.print();
      }
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(null);
    }
  };

  if (loading) return <LoadingState />;

  const history = status?.history || [];
  const lastResult = status?.last_result || null;
  const stateError = status?.state?.last_error;

  return (
    <div>
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      <div className="card mb-16">
        <div className="card-head">
          <div className="card-title">Restore drills</div>
          <span className="text-xs text-tertiary">Proof that restore works</span>
        </div>
        <div className="text-sm text-secondary mb-12 measure" style={{ marginTop: 12 }}>
          A restore drill copies a random sample of backed-up files to a temporary folder, checks
          every hash against the manifest, then deletes the temporary folder. A passed drill resets
          the restore reminder.
        </div>

        {status?.overdue && (
          <div className="alert alert-warn mb-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              Restore drill overdue — last passed drill was {status.days_since_last} days ago. Run a
              drill now.
            </span>
          </div>
        )}
        {stateError && !running && (
          <div className="alert alert-error mb-12">
            <span className="alert-icon" aria-label="Error" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>{stateError}</span>
          </div>
        )}
        {running && (
          <div className="alert alert-info mb-12">
            <span>
              Restore drill running ({status?.state?.phase || "working"}). You can leave this
              screen. The result is saved when it ends.
            </span>
          </div>
        )}
        {message && (
          <div className="text-sm mb-12" style={{ color: "var(--green)" }}>
            {message}
          </div>
        )}
        {reportMsg && <div className="text-sm mb-12">{reportMsg}</div>}

        <div className="grid-3" style={{ gap: 10, marginBottom: 12 }}>
          {[
            {
              label: "Last passed drill",
              value: status?.last_completed ? formatWhen(status.last_completed) : "Never",
            },
            {
              label: "Days since",
              value: status?.days_since_last != null ? `${status.days_since_last}d` : "—",
            },
            {
              label: "Next due",
              value: status?.next_due ? formatWhen(status.next_due) : "—",
            },
          ].map((s) => (
            <div key={s.label} className="stat-card">
              <div className="text-xs text-tertiary mb-4">{s.label}</div>
              <div className="text-sm">{s.value}</div>
            </div>
          ))}
        </div>

        {lastResult && (
          <div className="text-sm mb-12">
            Last drill:{" "}
            <span
              style={{
                color: lastResult.status === "success" ? "var(--green)" : "var(--red)",
                fontWeight: 600,
              }}
            >
              {lastResult.status === "success" ? "Passed" : "Failed"}
            </span>{" "}
            · {formatWhen(lastResult.completed_at || lastResult.due_date)} ·{" "}
            {lastResult.files_checked} checked, {lastResult.files_failed} failed
            {lastResult.notes ? ` — ${lastResult.notes}` : ""}
          </div>
        )}

        <div className="flex gap-10" style={{ flexWrap: "wrap" }}>
          <button className="btn btn-primary" onClick={runNow} disabled={running || busy === "run"}>
            {running ? "Drill running…" : busy === "run" ? "Starting…" : "Run restore drill now"}
          </button>
          <button
            className="btn btn-secondary"
            onClick={downloadReport}
            disabled={busy === "report"}
          >
            {busy === "report" ? "Building report…" : "PDF report"}
          </button>
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-head mb-12">
          <div className="card-title">Drill schedule</div>
        </div>
        <div className="flex gap-10 items-end" style={{ flexWrap: "wrap" }}>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="drill-interval">
              Run every (days)
            </label>
            <input
              id="drill-interval"
              className="fi"
              type="number"
              min={1}
              max={365}
              value={intervalDays}
              onChange={(e) => setIntervalDays(e.target.value)}
            />
          </div>
          <div className="fg" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="drill-files">
              Files per drill
            </label>
            <input
              id="drill-files"
              className="fi"
              type="number"
              min={1}
              max={50}
              value={filesCount}
              onChange={(e) => setFilesCount(e.target.value)}
            />
          </div>
          <label className="flex items-center gap-8 text-sm" style={{ height: 32 }}>
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            Run automatic drills
          </label>
          <label className="flex items-center gap-8 text-sm" style={{ height: 32 }}>
            <input
              type="checkbox"
              checked={emailReport}
              onChange={(e) => setEmailReport(e.target.checked)}
            />
            Email the result
          </label>
          <button
            className="btn btn-primary btn-sm"
            onClick={saveSettings}
            disabled={busy === "settings"}
          >
            {busy === "settings" ? "Saving…" : "Save drill settings"}
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-head mb-12">
          <div className="card-title">Drill history</div>
        </div>
        {history.length === 0 ? (
          <div className="text-sm text-secondary">
            No restore drills yet. Run a drill now, or run a real restore from the Restore page.
          </div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>When</th>
                <th>Trigger</th>
                <th>Status</th>
                <th>Checked</th>
                <th>Failed</th>
                <th>Duration</th>
                <th>Detail</th>
              </tr>
            </thead>
            <tbody>
              {history.map((record) => (
                <tr key={record.id}>
                  <td>{formatWhen(record.completed_at || record.due_date)}</td>
                  <td>
                    {record.kind === "auto"
                      ? "Automatic"
                      : record.kind === "restore"
                        ? "Restore"
                        : "Manual"}
                  </td>
                  <td
                    style={{
                      color: record.status === "success" ? "var(--green)" : "var(--red)",
                      fontWeight: 600,
                    }}
                  >
                    {record.status === "success" ? "Passed" : "Failed"}
                  </td>
                  <td>{record.files_checked}</td>
                  <td>{record.files_failed}</td>
                  <td>{formatDuration(record.duration_seconds)}</td>
                  <td>{firstError(record) || record.notes || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
