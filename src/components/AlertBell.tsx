import { useState, useEffect, useCallback, useRef } from "react";
import api from "../api-client";
import Icon, { type IconName } from "./Icon";
import type { Alert } from "../types";

const ALERT_LEVEL: Record<string, { tone: string; icon: IconName; label: string }> = {
  info: { tone: "info", icon: "bell", label: "Info" },
  warn: { tone: "warn", icon: "alert", label: "Warning" },
  error: { tone: "bad", icon: "close", label: "Error" },
  critical: { tone: "bad", icon: "alert", label: "Critical" },
};

export default function AlertBell() {
  const [open, setOpen] = useState(false);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [unread, setUnread] = useState(0);
  const [loading, setLoading] = useState(false);
  const panelRef = useRef<HTMLDivElement>(null);

  const fetchAlerts = useCallback(async () => {
    try {
      const data = await api.getAlerts();
      setAlerts(data.alerts || []);
      setUnread(data.unread_count || 0);
    } catch (e) {
      console.warn("AlertBell:", e);
    }
  }, []);

  useEffect(() => {
    fetchAlerts();
    const id = setInterval(() => {
      if (document.visibilityState === "visible") fetchAlerts();
    }, 15000);
    return () => clearInterval(id);
  }, [fetchAlerts]);

  useEffect(() => {
    const handler = () => fetchAlerts();
    window.addEventListener("ghostbackup-alert", handler);
    return () => window.removeEventListener("ghostbackup-alert", handler);
  }, [fetchAlerts]);

  useEffect(() => {
    if (!open) return;
    const handler = (e: MouseEvent) => {
      if (panelRef.current && !panelRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  const dismiss = async (id: number) => {
    try {
      await api.dismissAlert(id);
      setAlerts((a) => a.map((x) => (x.id === id ? { ...x, dismissed: true } : x)));
      setUnread((u) => Math.max(0, u - 1));
    } catch (e) {
      console.warn("AlertBell:", e);
    }
  };

  const dismissAll = async () => {
    setLoading(true);
    try {
      await api.dismissAllAlerts();
      setAlerts((a) => a.map((x) => ({ ...x, dismissed: true })));
      setUnread(0);
    } catch (e) {
      console.warn("AlertBell:", e);
    }
    setLoading(false);
  };

  const topAlert = alerts.find(
    (a) => !a.dismissed && (a.level === "critical" || a.level === "error")
  );
  const visible = alerts.filter((a) => !a.dismissed);

  return (
    <div className="alerts" ref={panelRef}>
      <button
        className={`icon-btn alerts-trigger ${unread > 0 ? "has-unread" : ""}`}
        aria-label="Alerts"
        aria-expanded={open}
        onClick={() => {
          setOpen((v) => !v);
          if (!open) fetchAlerts();
        }}
      >
        <span className="bell-icon">
          <Icon name="bell" size={15} />
        </span>
        {unread > 0 && (
          <span key={unread} className={`alerts-count ${topAlert ? "is-bad" : ""}`}>
            {unread > 9 ? "9+" : unread}
          </span>
        )}
      </button>

      {open && (
        <div className="alerts-panel" role="dialog" aria-label="Alerts">
          <div className="alerts-head">
            <div className="alerts-headings">
              <div className="alerts-title">Alerts</div>
              {unread > 0 && <div className="alerts-unread">{unread} unread</div>}
            </div>
            <div className="flex gap-6">
              <button
                className="btn btn-ghost btn-sm"
                onClick={dismissAll}
                disabled={loading || unread === 0}
              >
                Clear all
              </button>
              <button
                className="icon-btn icon-btn-sm"
                onClick={fetchAlerts}
                aria-label="Refresh alerts"
              >
                <Icon name="refresh" size={13} />
              </button>
            </div>
          </div>

          <div className="alerts-list">
            {visible.length === 0 ? (
              <div className="empty">
                <div className="empty-icon">
                  <Icon name="bell" size={22} />
                </div>
                No active alerts
              </div>
            ) : (
              visible.map((a) => {
                const lvl = ALERT_LEVEL[a.level] || ALERT_LEVEL.info;
                return (
                  <div key={a.id} className="alert-row">
                    <span
                      className={`alert-row-icon tone-${lvl.tone}`}
                      aria-label={lvl.label}
                      role="img"
                    >
                      <Icon name={lvl.icon} size={14} />
                    </span>
                    <div className="alert-row-body">
                      <div className="alert-row-title">{a.title}</div>
                      <div className="alert-row-text">{a.body}</div>
                      <div className="alert-row-meta">
                        {a.ts
                          ? new Date(a.ts).toLocaleTimeString([], {
                              hour: "2-digit",
                              minute: "2-digit",
                            })
                          : ""}
                        {a.run_id && <span>Run #{a.run_id}</span>}
                      </div>
                    </div>
                    <button
                      className="icon-btn icon-btn-sm"
                      onClick={() => dismiss(a.id)}
                      aria-label={`Dismiss ${a.title}`}
                    >
                      <Icon name="close" size={12} />
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}
