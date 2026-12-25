import { useState, useEffect } from "react";
import api from "../api-client";
import StatusPill from "../components/StatusPill";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type { RunSummary, LogEntry } from "../types";

const LEVELS = ["ALL", "INFO", "WARN", "ERROR"];

const LEVEL_TONE: Record<string, string> = {
  INFO: "text-secondary",
  WARN: "text-amber",
  ERROR: "text-red",
};

export default function LogsViewer() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [sel, setSel] = useState<RunSummary | null>(null);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [rd, setRd] = useState<RunSummary | null>(null);
  const [filter, setFilter] = useState("ALL");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);
  const [reportBusy, setReportBusy] = useState(false);
  const [reportMsg, setReportMsg] = useState<string | null>(null);
  const [exportBusy, setExportBusy] = useState(false);

  useEffect(() => {
    api
      .getRuns(30)
      .then((d) => {
        setRuns(d);
        if (d[0]) setSel(d[0]);
      })
      .catch((e) => setError(e as Error))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    if (!sel) return;
    Promise.all([api.getRunLogs(sel.id, filter === "ALL" ? undefined : filter), api.getRun(sel.id)])
      .then(([l, r]) => {
        setLogs(l);
        setRd(r);
      })
      .catch((e) => setError(e as Error));
  }, [sel, filter]);

  const filtered = search
    ? logs.filter((l) => l.message?.toLowerCase().includes(search.toLowerCase()))
    : logs;

  const exportCsv = () => {
    const escape = (v: unknown) => {
      let s = String(v ?? "").replace(/"/g, '""');
      if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
      return `"${s}"`;
    };
    const rows = [
      ["Time", "Level", "Message"],
      ...filtered.map((l) => [l.logged_at, l.level, l.message]),
    ];
    const blob = new Blob([rows.map((r) => r.map(escape).join(",")).join("\n")], {
      type: "text/csv",
    });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `run_${sel?.id}_logs.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };

  const exportRuns = async () => {
    setExportBusy(true);
    setError(null);
    try {
      await api.exportRunsCsv();
    } catch (e) {
      setError(e as Error);
    } finally {
      setExportBusy(false);
    }
  };

  const downloadReport = async () => {
    setReportBusy(true);
    setError(null);
    setReportMsg(null);
    try {
      const html = await api.healthReportHtml();
      const defaultName = `GhostBackup Health Report ${new Date().toISOString().slice(0, 10)}.pdf`;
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
      setReportBusy(false);
    }
  };

  const summary = rd
    ? [
        { k: "Transferred", v: rd.files_transferred },
        { k: "Failed", v: rd.files_failed },
        { k: "Duration", v: rd.duration_human },
        { k: "Data", v: rd.bytes_human },
        { k: "Status", v: <StatusPill status={rd.status} /> },
        { k: "Run ID", v: `#${rd.id}` },
      ]
    : [];

  return (
    <div className="grid-2-1" style={{ alignItems: "start" }}>
      <div className="flex flex-col gap-16 min-w-0">
        <ErrBanner error={error} onDismiss={() => setError(null)} />

        <section className="card">
          <div className="card-head">
            <div className="card-title">
              {sel ? `Run #${sel.id} · ${sel.started_at?.slice(0, 10)}` : "Select a run"}
            </div>
            <div className="log-tools">
              <div className="seg" role="group" aria-label="Filter by level">
                {LEVELS.map((f) => (
                  <button
                    key={f}
                    className={`seg-btn ${filter === f ? "is-active" : ""}`}
                    aria-pressed={filter === f}
                    onClick={() => setFilter(f)}
                  >
                    {f}
                  </button>
                ))}
              </div>
              <button className="btn btn-secondary btn-sm" onClick={exportCsv} disabled={!sel}>
                <Icon name="download" size={12} />
                Export
              </button>
            </div>
          </div>

          <div className="log-search">
            <Icon name="search" size={14} />
            <input
              className="log-search-input"
              placeholder="Search logs…"
              aria-label="Search logs"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>

          <div className="scroll-panel">
            {!sel ? (
              <div className="empty">
                <div className="empty-icon">No run selected</div>
                Select a run from the right panel
              </div>
            ) : filtered.length === 0 ? (
              <div className="empty">
                <div className="empty-icon">No matching entries</div>
                No logs found
              </div>
            ) : (
              <table className="table log-table">
                <thead>
                  <tr>
                    <th style={{ width: 76 }}>Time</th>
                    <th style={{ width: 64 }}>Level</th>
                    <th>Message</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((l, i) => (
                    <tr key={i}>
                      <td className="mono text-tertiary">{l.logged_at?.slice(11, 19)}</td>
                      <td>
                        <span className={`log-level ${LEVEL_TONE[l.level] || "text-secondary"}`}>
                          {l.level}
                        </span>
                      </td>
                      <td className="mono log-message">{l.message}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </section>

        {rd && (
          <section className="card">
            <div className="card-head">
              <div className="card-title">Run Summary</div>
            </div>
            <div className="mini-register">
              {summary.map((s) => (
                <div className="mini-cell" key={s.k}>
                  <div className="register-label">{s.k}</div>
                  <div className="mini-value">{s.v}</div>
                </div>
              ))}
            </div>
          </section>
        )}
      </div>

      <aside className="card run-index">
        <div className="card-head">
          <div className="card-title">Run History</div>
          <div className="flex gap-8">
            <button
              className="btn btn-secondary btn-sm"
              onClick={exportRuns}
              disabled={loading || runs.length === 0 || exportBusy}
            >
              <Icon name="download" size={12} />
              {exportBusy ? "Exporting…" : "Export CSV"}
            </button>
            <button
              className="btn btn-secondary btn-sm"
              onClick={downloadReport}
              disabled={reportBusy}
            >
              <Icon name="download" size={12} />
              {reportBusy ? "Preparing…" : "PDF Report"}
            </button>
          </div>
        </div>
        {reportMsg && (
          <div className="text-xs text-green" style={{ padding: "0 14px 10px" }}>
            {reportMsg}
          </div>
        )}
        {loading ? (
          <LoadingState />
        ) : runs.length === 0 ? (
          <div className="empty">
            <div className="empty-icon">No runs recorded</div>
            No runs yet
          </div>
        ) : (
          <div className="scroll-panel">
            {runs.map((r) => (
              <div
                key={r.id}
                className={`run-item ${sel?.id === r.id ? "selected" : ""}`}
                onClick={() => setSel(r)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    setSel(r);
                  }
                }}
              >
                <div className="flex justify-between items-center mb-4">
                  <span className="semibold text-primary">Run #{r.id}</span>
                  <StatusPill status={r.status} />
                </div>
                <div className="text-xs text-tertiary mono">
                  {r.started_at?.slice(0, 16).replace("T", " ")} · {r.duration_human}
                </div>
                <div className="text-xs text-tertiary mt-4">
                  {r.files_transferred} files transferred
                </div>
              </div>
            ))}
          </div>
        )}
      </aside>
    </div>
  );
}
