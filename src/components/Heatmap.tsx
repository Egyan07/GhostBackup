import type { RunSummary } from "../types";

interface HeatmapProps {
  runs: RunSummary[];
}

export default function Heatmap({ runs }: HeatmapProps) {
  return (
    <div className="heatmap" role="img" aria-label="Backup run history, last 30 days">
      {runs.map((r, i) => (
        <div
          key={r.id}
          className={`hm-day ${r.status || "none"}`}
          style={{ animationDelay: `${Math.min(i * 16, 380)}ms` }}
          title={`${r.started_at?.slice(0, 10)} — ${(r.status || "").toUpperCase()} — ${r.files_transferred || 0} files`}
        />
      ))}
    </div>
  );
}
