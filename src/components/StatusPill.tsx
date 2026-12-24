interface StatusPillProps {
  status?: string;
}

const CONFIG: Record<string, { cls: string; label: string }> = {
  success: { cls: "pill-success", label: "Success" },
  failed: { cls: "pill-failed", label: "Failed" },
  partial: { cls: "pill-partial", label: "Partial" },
  running: { cls: "pill-running", label: "Running" },
  cancelling: { cls: "pill-partial", label: "Cancelling" },
  cancelled: { cls: "pill-partial", label: "Cancelled" },
  interrupted: { cls: "pill-failed", label: "Interrupted" },
  idle: { cls: "pill-idle", label: "Idle" },
};

export default function StatusPill({ status }: StatusPillProps) {
  const c = (status && CONFIG[status]) || {
    cls: "pill-idle",
    label: status || "Unknown",
  };
  return (
    <span className={`pill ${c.cls}`}>
      <span className="pill-dot" />
      {c.label}
    </span>
  );
}
