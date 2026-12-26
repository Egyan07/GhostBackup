import { useState, useEffect, useRef, type ComponentType } from "react";
import AlertBell from "./components/AlertBell";
import Dashboard from "./pages/Dashboard";
import LiveRun from "./pages/LiveRun";
import LogsViewer from "./pages/LogsViewer";
import BackupConfig from "./pages/BackupConfig";
import RestoreUI from "./pages/RestoreUI";
import VersionHistory from "./pages/VersionHistory";
import Images from "./pages/Images";
import RecoveryMedia from "./pages/RecoveryMedia";
import Settings from "./pages/Settings";
import api from "./api-client";
import Icon, { LogoMark, type IconName } from "./components/Icon";
import KeyBackupModal, { type EncryptionKeyInfo } from "./components/KeyBackupModal";
import { PageErrorBoundary } from "./components/ErrorBoundary";
import type { HealthData } from "./types";

interface NavEntry {
  id: string;
  label: string;
  icon: IconName;
  sec: string;
}

const NAV: NavEntry[] = [
  { id: "dashboard", label: "Dashboard", icon: "dashboard", sec: "Monitor" },
  { id: "liverun", label: "Live Run", icon: "play", sec: "Monitor" },
  { id: "logs", label: "Logs", icon: "logs", sec: "Monitor" },
  { id: "config", label: "Backup Config", icon: "config", sec: "Configure" },
  { id: "restore", label: "Restore", icon: "restore", sec: "Configure" },
  { id: "history", label: "Version History", icon: "history", sec: "Configure" },
  { id: "images", label: "Full Images", icon: "drive", sec: "Configure" },
  { id: "recovery", label: "Recovery Media", icon: "shield", sec: "Configure" },
  { id: "settings", label: "Settings", icon: "settings", sec: "Configure" },
];

const PAGE_TITLES: Record<string, string> = {
  dashboard: "Dashboard",
  liverun: "Live Run",
  logs: "Logs & History",
  config: "Backup Config",
  restore: "Restore",
  history: "Version History",
  images: "Full Disk Images",
  recovery: "Recovery Media",
  settings: "Settings",
};

const PAGES: Record<string, ComponentType> = {
  dashboard: Dashboard,
  liverun: LiveRun,
  logs: LogsViewer,
  config: BackupConfig,
  restore: RestoreUI,
  history: VersionHistory,
  images: Images,
  recovery: RecoveryMedia,
  settings: Settings,
};

function PageView({ screen }: { screen: string }) {
  const Page = PAGES[screen] ?? Dashboard;
  return (
    <PageErrorBoundary key={screen} pageName={PAGE_TITLES[screen] || screen}>
      <Page />
    </PageErrorBoundary>
  );
}

function formatNextRun(health: HealthData | null): string {
  if (!health?.next_run) return "--:--";
  return new Date(health.next_run).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export default function App() {
  const [screen, setScreen] = useState("dashboard");
  const [health, setHealth] = useState<HealthData | null>(null);
  const [clock, setClock] = useState("");
  const [appVersion, setAppVersion] = useState("v3.0.0");
  const [appAuthor, setAppAuthor] = useState("");
  const [theme, setTheme] = useState(() => localStorage.getItem("gb-theme") || "light");
  const [keyBackup, setKeyBackup] = useState<EncryptionKeyInfo | null>(null);
  const contentRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("gb-theme", theme);
  }, [theme]);

  useEffect(() => {
    if (contentRef.current) contentRef.current.scrollTop = 0;
  }, [screen]);

  useEffect(() => {
    window.ghostbackup?.version?.().then((v) => {
      if (v) setAppVersion("v" + v);
    });
    window.ghostbackup?.author?.().then((a) => {
      if (a) setAppAuthor(a);
    });
  }, []);

  useEffect(() => {
    if (localStorage.getItem("gb-key-backup-ack") === "1") return;
    let cancelled = false;
    window.ghostbackup
      ?.getEncryptionKey?.()
      .then((info) => {
        if (!cancelled && info?.packaged && info.key) setKeyBackup(info);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const acknowledgeKeyBackup = () => {
    localStorage.setItem("gb-key-backup-ack", "1");
    setKeyBackup(null);
  };

  useEffect(() => {
    const tick = () => {
      const n = new Date();
      setClock(
        `${String(n.getHours()).padStart(2, "0")}:${String(n.getMinutes()).padStart(2, "0")}:${String(n.getSeconds()).padStart(2, "0")}`
      );
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    const check = () =>
      api
        .health()
        .then(setHealth)
        .catch(() => setHealth(null));
    check();
    const id = setInterval(check, 10000);
    return () => clearInterval(id);
  }, []);

  // Forward Electron alert:new IPC to DOM event so AlertBell can hear it
  useEffect(() => {
    if (!window.ghostbackup?.onAlertNew) return;
    const unsub = window.ghostbackup.onAlertNew(() => {
      window.dispatchEvent(new Event("ghostbackup-alert"));
    });
    return () => unsub?.();
  }, []);

  const sections = [...new Set(NAV.map((n) => n.sec))];
  const dotCls = health
    ? health.scheduler_running
      ? "status-dot"
      : "status-dot idle"
    : "status-dot err";
  const schedulerLabel = health
    ? health.scheduler_running
      ? "Scheduler running"
      : "Scheduler paused"
    : "Connecting";

  return (
    <div className="app">
      <nav className="sidebar" aria-label="Sections">
        <div className="sidebar-logo">
          <LogoMark size={28} />
          <div className="logo-name">GhostBackup</div>
          <span className="sr-only">Backup, recovery and protection</span>
        </div>

        <div className="sidebar-status">
          <div className="status-row">
            <div className={dotCls} />
            <span>{schedulerLabel}</span>
          </div>
        </div>

        <div className="sidebar-nav">
          {sections.map((sec) => (
            <div key={sec}>
              <div className="sidebar-section-label">{sec}</div>
              {NAV.filter((n) => n.sec === sec).map((n) => (
                <div
                  key={n.id}
                  className={`nav-item ${screen === n.id ? "active" : ""}`}
                  onClick={() => setScreen(n.id)}
                  role="button"
                  tabIndex={0}
                  aria-current={screen === n.id ? "page" : undefined}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setScreen(n.id);
                    }
                  }}
                >
                  <span className="nav-icon">
                    <Icon name={n.icon} size={16} />
                  </span>
                  <span>{n.label}</span>
                </div>
              ))}
            </div>
          ))}
        </div>

        <div className="sidebar-footer">
          <span className="version-chip">{appVersion}</span>
          {appAuthor && <span>{appAuthor}</span>}
        </div>
      </nav>

      <div className="main">
        <header className="topbar">
          <div className="topbar-title" key={screen}>
            {PAGE_TITLES[screen]}
          </div>
          <div className="topbar-meta">
            <div className="meta-item">
              Next run<span className="mono">{formatNextRun(health)}</span>
            </div>
            <div className="meta-badge">
              <Icon name="clock" size={13} />
              {clock}
            </div>
            <button
              className="icon-btn"
              onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
              aria-label={theme === "dark" ? "Use light theme" : "Use dark theme"}
              title={theme === "dark" ? "Use light theme" : "Use dark theme"}
            >
              <span className="theme-icon" key={theme}>
                <Icon name={theme === "dark" ? "sun" : "moon"} size={15} />
              </span>
            </button>
            <AlertBell />
          </div>
        </header>
        <div className="content" ref={contentRef}>
          <PageView screen={screen} />
        </div>
      </div>
      {keyBackup && <KeyBackupModal info={keyBackup} onConfirm={acknowledgeKeyBackup} />}
    </div>
  );
}
