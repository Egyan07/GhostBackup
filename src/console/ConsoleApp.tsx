import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { LogoMark } from "../components/Icon";
import ConsoleIcon, { type ConsoleIconName } from "./ConsoleIcon";
import api, {
  ApiError,
  type AgentAlert,
  type AgentDetail,
  type AgentView,
  type AuditEntry,
  type ConsoleUser,
  type EmailOutboxEntry,
  type EnrollmentCode,
  type LoginChallenge,
  type Overview,
  type Permissions,
  type Session,
  type SmtpSettings,
} from "./api";

type Screen =
  | "overview"
  | "agents"
  | "alerts"
  | "users"
  | "enrollment"
  | "smtp"
  | "audit"
  | "security";

interface ActiveSession {
  user: ConsoleUser;
  permissions: Permissions;
}

function errorText(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "Something went wrong. Try again.";
}

function isUnauthorized(err: unknown): boolean {
  return (
    (err instanceof ApiError && err.status === 401) ||
    (typeof err === "object" &&
      err !== null &&
      "status" in err &&
      (err as { status?: number }).status === 401)
  );
}

function formatDate(value: string | null | undefined): string {
  if (!value) return "Never";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(undefined, {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "Unknown";
  let size = value;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

function encryptionLabel(value: boolean | null | undefined): string {
  if (value === null || value === undefined) return "Unknown";
  return value ? "Active" : "Inactive";
}

function formatDuration(seconds: number): string {
  if (!seconds) return "0s";
  if (seconds < 60) return `${seconds}s`;
  const mins = Math.floor(seconds / 60);
  const rest = seconds % 60;
  if (mins < 60) return `${mins}m ${rest}s`;
  return `${Math.floor(mins / 60)}h ${mins % 60}m`;
}

function healthLabel(agent: AgentView): string {
  switch (agent.health) {
    case "ok":
      return "Healthy";
    case "paused":
      return "Backups paused";
    case "warning":
      return "Run partial";
    case "error":
      return "Run failed";
    case "interrupted":
      return "Run interrupted";
    case "offline":
      return "Offline";
    default:
      return "No run yet";
  }
}

function StatusDot({ tone }: { tone: string }) {
  return <span className={`gb-dot gb-dot-${tone}`} aria-hidden="true" />;
}

function healthTone(agent: AgentView): string {
  if (agent.health === "ok") return "ok";
  if (agent.health === "paused" || agent.health === "warning") return "warn";
  if (agent.health === "interrupted") return "warn";
  if (agent.health === "error") return "error";
  return "muted";
}

function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <label className="gb-field">
      <span className="gb-field-label">{label}</span>
      {children}
      {hint ? <span className="gb-hint">{hint}</span> : null}
    </label>
  );
}

function Notice({ tone, children }: { tone: "ok" | "error" | "info"; children: ReactNode }) {
  return (
    <div className={`gb-notice gb-notice-${tone}`} role={tone === "error" ? "alert" : "status"}>
      {children}
    </div>
  );
}

// ── First-run setup and login ────────────────────────────────────────────────

function MfaSetupPanel({ onDone }: { onDone: () => void }) {
  const [setup, setSetup] = useState<{
    secret: string;
    otpauth_uri: string;
    qr_data_uri: string;
  } | null>(null);
  const [code, setCode] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    api
      .mfaSetup()
      .then((data) => {
        if (active) setSetup(data);
      })
      .catch((err) => {
        if (active) setError(errorText(err));
      });
    return () => {
      active = false;
    };
  }, []);

  const verify = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const result = await api.mfaVerify(code.trim());
      setRecoveryCodes(result.recovery_codes);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  if (recoveryCodes) {
    return (
      <div className="gb-stack">
        <Notice tone="ok">Authenticator MFA is enabled.</Notice>
        <p className="gb-muted">
          Save these recovery codes now. They are shown once and each code works once if you lose
          your authenticator app.
        </p>
        <pre>{recoveryCodes.join("\n")}</pre>
        <button className="gb-btn gb-btn-primary" type="button" onClick={onDone}>
          I saved these codes
        </button>
      </div>
    );
  }

  if (!setup) {
    return error ? (
      <Notice tone="error">{error}</Notice>
    ) : (
      <p className="gb-muted">Preparing authenticator setup...</p>
    );
  }

  return (
    <div className="gb-stack">
      <p className="gb-muted">
        Scan this QR code with your authenticator app, or add the setup key, then enter the 6-digit
        code it shows.
      </p>
      <img className="gb-qr" src={setup.qr_data_uri} alt="QR code for authenticator setup" />
      <p>
        <code>{setup.secret}</code>
      </p>
      <p className="gb-small">
        <a href={setup.otpauth_uri}>Open in authenticator app</a>
      </p>
      <form onSubmit={verify} className="gb-stack">
        <Field label="6-digit code">
          <input
            value={code}
            onChange={(e) => setCode(e.target.value)}
            autoComplete="one-time-code"
            inputMode="numeric"
            required
          />
        </Field>
        {error ? <Notice tone="error">{error}</Notice> : null}
        <button className="gb-btn gb-btn-primary" type="submit" disabled={busy}>
          {busy ? "Checking code..." : "Enable MFA"}
        </button>
      </form>
    </div>
  );
}

function MfaRequiredScreen({ onDone }: { onDone: () => void }) {
  return (
    <main className="gb-auth-wrap">
      <section className="gb-auth-card">
        <div className="gb-auth-brand">
          <LogoMark size={30} />
          <span>GhostBackup</span>
        </div>
        <h1>Set up authenticator MFA</h1>
        <p className="gb-muted">
          Admin accounts must use an authenticator app before they can open the console.
        </p>
        <MfaSetupPanel onDone={onDone} />
      </section>
    </main>
  );
}

function SetupScreen({ onDone }: { onDone: (session: ActiveSession) => void }) {
  const [setupToken, setSetupToken] = useState("");
  const [username, setUsername] = useState("admin");
  const [displayName, setDisplayName] = useState("Console Admin");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (password.length < 12) {
      setError("Password must be at least 12 characters.");
      return;
    }
    if (password !== confirm) {
      setError("Passwords do not match.");
      return;
    }
    setBusy(true);
    try {
      const session: Session = await api.setup({
        setup_token: setupToken.trim(),
        username: username.trim(),
        display_name: displayName.trim(),
        password,
      });
      api.setToken(session.token);
      onDone({ user: session.user, permissions: session.permissions });
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="gb-auth-wrap">
      <section className="gb-auth-card">
        <div className="gb-auth-brand">
          <LogoMark size={30} />
          <span>GhostBackup</span>
        </div>
        <h1>Set up the central console</h1>
        <p className="gb-muted">
          Create the first administrator. The setup token is in the console startup log or in the
          setup token file.
        </p>
        <form onSubmit={submit} className="gb-stack">
          <Field label="Setup token">
            <input
              value={setupToken}
              onChange={(e) => setSetupToken(e.target.value)}
              autoComplete="off"
              required
            />
          </Field>
          <Field label="Admin user name">
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              required
            />
          </Field>
          <Field label="Display name">
            <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
          </Field>
          <Field label="Password" hint="At least 12 characters.">
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
              required
            />
          </Field>
          <Field label="Confirm password">
            <input
              type="password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password"
              required
            />
          </Field>
          {error ? <Notice tone="error">{error}</Notice> : null}
          <button className="gb-btn gb-btn-primary" type="submit" disabled={busy}>
            {busy ? "Creating admin..." : "Create admin"}
          </button>
        </form>
      </section>
    </main>
  );
}

function LoginScreen({ onDone }: { onDone: (session: ActiveSession) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [mfaRequired, setMfaRequired] = useState(false);
  const [sso, setSso] = useState<{ enabled: boolean; display_name: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    api
      .sso()
      .then((data) => {
        if (active) setSso(data);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const result: Session | LoginChallenge = mfaRequired
        ? await api.login(username.trim(), password, code.trim())
        : await api.login(username.trim(), password);
      if ("mfa_required" in result) {
        setMfaRequired(true);
        return;
      }
      api.setToken(result.token);
      onDone({ user: result.user, permissions: result.permissions });
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="gb-auth-wrap">
      <section className="gb-auth-card">
        <div className="gb-auth-brand">
          <LogoMark size={30} />
          <span>GhostBackup</span>
        </div>
        <h1>Sign in to the console</h1>
        <form onSubmit={submit} className="gb-stack">
          <Field label="User name">
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              required
            />
          </Field>
          <Field label="Password">
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
            />
          </Field>
          {mfaRequired ? (
            <Field
              label="Authentication code"
              hint="6-digit code from your authenticator app, or a recovery code."
            >
              <input
                value={code}
                onChange={(e) => setCode(e.target.value)}
                autoComplete="one-time-code"
                required
              />
            </Field>
          ) : null}
          {error ? <Notice tone="error">{error}</Notice> : null}
          <button className="gb-btn gb-btn-primary" type="submit" disabled={busy}>
            {busy ? "Signing in..." : mfaRequired ? "Verify and sign in" : "Sign in"}
          </button>
        </form>
        {sso?.enabled ? (
          <div className="gb-stack">
            <p className="gb-muted gb-small">or</p>
            <a className="gb-btn gb-btn-full" href="/api/auth/oidc/start">
              Sign in with {sso.display_name}
            </a>
          </div>
        ) : null}
      </section>
    </main>
  );
}

// ── Pages ────────────────────────────────────────────────────────────────────

function StatCard({
  label,
  value,
  tone,
}: {
  label: string;
  value: string | number;
  tone?: string;
}) {
  return (
    <div className="gb-stat">
      <span className="gb-stat-value">{value}</span>
      <span className="gb-stat-label">
        {tone ? <StatusDot tone={tone} /> : null}
        {label}
      </span>
    </div>
  );
}

function AlertRow({
  alert,
  canDismiss,
  onDismiss,
}: {
  alert: AgentAlert;
  canDismiss: boolean;
  onDismiss: (id: number) => void;
}) {
  const level = alert.level.toLowerCase();
  const tone =
    level === "critical" || level === "error"
      ? "error"
      : level === "warn" || level === "warning"
        ? "warn"
        : "muted";
  return (
    <li className={`gb-alert-row ${alert.dismissed ? "gb-alert-dismissed" : ""}`}>
      <StatusDot tone={tone} />
      <div className="gb-alert-main">
        <div className="gb-alert-title">
          {alert.title}
          <span className="gb-tag">{alert.level}</span>
          {alert.dismissed ? <span className="gb-tag">Dismissed</span> : null}
        </div>
        <div className="gb-muted gb-small">
          {alert.agent_name ? `${alert.agent_name} · ` : ""}
          {formatDate(alert.created_at)}
        </div>
      </div>
      {canDismiss && !alert.dismissed ? (
        <button className="gb-btn gb-btn-ghost" type="button" onClick={() => onDismiss(alert.id)}>
          Dismiss
        </button>
      ) : null}
    </li>
  );
}

function OverviewPage({
  session,
  onSelectAgent,
  onError,
  onOpenAlerts,
}: {
  session: ActiveSession;
  onSelectAgent: (id: number) => void;
  onError: (err: unknown) => void;
  onOpenAlerts: () => void;
}) {
  const [data, setData] = useState<Overview | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      setData(await api.overview());
    } catch (err) {
      onError(err);
    } finally {
      setLoading(false);
    }
  }, [onError]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 15000);
    return () => window.clearInterval(timer);
  }, [load]);

  const dismiss = async (id: number) => {
    try {
      await api.dismissAlert(id);
      await load();
    } catch (err) {
      onError(err);
    }
  };

  if (loading && !data) return <div className="gb-muted">Loading overview...</div>;
  if (!data) return null;
  const { counts } = data;
  return (
    <div className="gb-stack-lg">
      <div className="gb-stats">
        <StatCard label="Agents" value={counts.agents} />
        <StatCard label="Online" value={counts.online} tone="ok" />
        <StatCard
          label="Offline"
          value={counts.offline}
          tone={counts.offline ? "error" : "muted"}
        />
        <StatCard label="Healthy" value={counts.healthy} tone="ok" />
        <StatCard
          label="Open alerts"
          value={counts.open_alerts}
          tone={counts.open_alerts ? "error" : "muted"}
        />
      </div>

      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Agents</h2>
          <button className="gb-btn gb-btn-ghost" type="button" onClick={() => void load()}>
            <ConsoleIcon name="refresh" size={15} />
            Refresh
          </button>
        </div>
        {data.agents.length === 0 ? (
          <p className="gb-muted">
            No agents yet. Create an enrollment code, then enroll a backup PC with the console URL
            and the code.
          </p>
        ) : (
          <div className="gb-table-wrap">
            <table className="gb-table">
              <thead>
                <tr>
                  <th>Agent</th>
                  <th>Health</th>
                  <th>Last seen</th>
                  <th>Last backup</th>
                  <th>Restore drill</th>
                  <th>Disk free</th>
                  <th>Alerts</th>
                </tr>
              </thead>
              <tbody>
                {data.agents.map((agent) => (
                  <tr
                    key={agent.id}
                    onClick={() => onSelectAgent(agent.id)}
                    className="gb-row-link"
                  >
                    <td>
                      <div className="gb-strong">{agent.name}</div>
                      <div className="gb-muted gb-small">
                        {agent.machine_name || "Unknown machine"}
                      </div>
                    </td>
                    <td>
                      <span className="gb-health">
                        <StatusDot tone={healthTone(agent)} />
                        {healthLabel(agent)}
                      </span>
                    </td>
                    <td>{formatDate(agent.last_seen_at)}</td>
                    <td>
                      {agent.last_run_status || "No run"}
                      {agent.last_run_finished_at ? (
                        <div className="gb-muted gb-small">
                          {formatDate(agent.last_run_finished_at)}
                        </div>
                      ) : null}
                    </td>
                    <td>
                      {agent.last_drill_status
                        ? agent.last_drill_status === "success"
                          ? "Passed"
                          : "Failed"
                        : "No drill"}
                      {agent.last_drill_at ? (
                        <div className="gb-muted gb-small">
                          {formatDate(agent.last_drill_at)}
                          {agent.last_drill_files_checked != null
                            ? ` · ${agent.last_drill_files_checked} checked`
                            : ""}
                        </div>
                      ) : null}
                    </td>
                    <td>
                      {agent.disk_free_percent === null ? "Unknown" : `${agent.disk_free_percent}%`}
                    </td>
                    <td>{agent.alert_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Recent alerts</h2>
          <button className="gb-btn gb-btn-ghost" type="button" onClick={onOpenAlerts}>
            All alerts
          </button>
        </div>
        {data.alerts.length === 0 ? (
          <p className="gb-muted">No open alerts.</p>
        ) : (
          <ul className="gb-alert-list">
            {data.alerts.map((alert) => (
              <AlertRow
                key={alert.id}
                alert={alert}
                canDismiss={session.permissions.dismiss_alerts}
                onDismiss={(id) => void dismiss(id)}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function AgentsPage({
  session,
  selectedId,
  onSelect,
  onError,
}: {
  session: ActiveSession;
  selectedId: number | null;
  onSelect: (id: number | null) => void;
  onError: (err: unknown) => void;
}) {
  const [agents, setAgents] = useState<AgentView[]>([]);
  const [detail, setDetail] = useState<AgentDetail | null>(null);
  const [newAgentToken, setNewAgentToken] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const loadList = useCallback(async () => {
    try {
      setAgents(await api.agents());
    } catch (err) {
      onError(err);
    } finally {
      setLoading(false);
    }
  }, [onError]);

  const loadDetail = useCallback(
    async (id: number) => {
      try {
        setDetail(await api.agent(id));
      } catch (err) {
        onError(err);
      }
    },
    [onError]
  );

  useEffect(() => {
    void loadList();
  }, [loadList]);

  useEffect(() => {
    setNewAgentToken(null);
    if (selectedId === null) {
      setDetail(null);
      return;
    }
    void loadDetail(selectedId);
    const timer = window.setInterval(() => void loadDetail(selectedId), 15000);
    return () => window.clearInterval(timer);
  }, [selectedId, loadDetail]);

  const dismiss = async (id: number) => {
    try {
      await api.dismissAlert(id);
      if (selectedId !== null) await loadDetail(selectedId);
    } catch (err) {
      onError(err);
    }
  };

  const rotateAgentToken = async (id: number) => {
    if (
      !window.confirm(
        "Rotate this agent token? The PC will stop sending updates until you enter the new token in GhostBackup Settings."
      )
    ) {
      return;
    }
    try {
      const result = await api.rotateAgentToken(id);
      setNewAgentToken(result.agent_token);
    } catch (err) {
      onError(err);
    }
  };

  const removeAgent = async (id: number) => {
    if (
      !window.confirm(
        "Remove this agent? Heartbeats from this PC will stop until it enrolls again."
      )
    ) {
      return;
    }
    try {
      await api.deleteAgent(id);
      onSelect(null);
      await loadList();
    } catch (err) {
      onError(err);
    }
  };

  if (selectedId !== null) {
    if (!detail) return <div className="gb-muted">Loading agent...</div>;
    const { agent, runs, alerts } = detail;
    return (
      <div className="gb-stack-lg">
        <button
          className="gb-btn gb-btn-ghost gb-back"
          type="button"
          onClick={() => onSelect(null)}
        >
          <ConsoleIcon name="arrowLeft" size={16} />
          Back to agents
        </button>
        <section className="gb-card">
          <div className="gb-card-head">
            <div>
              <h2>{agent.name}</h2>
              <div className="gb-muted gb-small">
                {agent.machine_name || "Unknown machine"} · version {agent.app_version || "unknown"}
              </div>
            </div>
            {session.permissions.remove_agents ? (
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <button
                  className="gb-btn gb-btn-ghost"
                  type="button"
                  onClick={() => void rotateAgentToken(agent.id)}
                >
                  Rotate token
                </button>
                <button
                  className="gb-btn gb-btn-danger"
                  type="button"
                  onClick={() => void removeAgent(agent.id)}
                >
                  Remove agent
                </button>
              </div>
            ) : null}
          </div>
          {newAgentToken ? (
            <Notice tone="info">
              <strong>New agent token:</strong> <code>{newAgentToken}</code>. Copy it now and enter
              it in GhostBackup Settings on {agent.name}. It is shown only once.
            </Notice>
          ) : null}
          <div className="gb-facts">
            <div>
              <span className="gb-muted gb-small">Health</span>
              <span className="gb-health">
                <StatusDot tone={healthTone(agent)} />
                {healthLabel(agent)}
              </span>
            </div>
            <div>
              <span className="gb-muted gb-small">Last seen</span>
              <span>{formatDate(agent.last_seen_at)}</span>
            </div>
            <div>
              <span className="gb-muted gb-small">Encryption</span>
              <span>{encryptionLabel(agent.encryption_enabled)}</span>
            </div>
            <div>
              <span className="gb-muted gb-small">Backups</span>
              <span>{agent.backups_paused ? "Paused by ransomware guard" : "Normal"}</span>
            </div>
            <div>
              <span className="gb-muted gb-small">Disk free</span>
              <span>
                {formatBytes(agent.disk_free_bytes)} of {formatBytes(agent.disk_total_bytes)}
              </span>
            </div>
            <div>
              <span className="gb-muted gb-small">Enrolled</span>
              <span>{formatDate(agent.enrolled_at)}</span>
            </div>
          </div>
        </section>

        <section className="gb-card">
          <div className="gb-card-head">
            <h2>Backup runs</h2>
          </div>
          {runs.length === 0 ? (
            <p className="gb-muted">No runs reported yet.</p>
          ) : (
            <div className="gb-table-wrap">
              <table className="gb-table">
                <thead>
                  <tr>
                    <th>Run</th>
                    <th>Status</th>
                    <th>Finished</th>
                    <th>Files</th>
                    <th>Size</th>
                    <th>Duration</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((run) => (
                    <tr key={run.id}>
                      <td>#{run.local_run_id}</td>
                      <td>{run.status}</td>
                      <td>{formatDate(run.finished_at || run.started_at)}</td>
                      <td>
                        {run.files_transferred} moved
                        {run.files_failed ? ` · ${run.files_failed} failed` : ""}
                      </td>
                      <td>{formatBytes(run.bytes_transferred)}</td>
                      <td>{formatDuration(run.duration_seconds)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="gb-card">
          <div className="gb-card-head">
            <h2>Alerts</h2>
          </div>
          {alerts.length === 0 ? (
            <p className="gb-muted">No open alerts for this agent.</p>
          ) : (
            <ul className="gb-alert-list">
              {alerts.map((alert) => (
                <AlertRow
                  key={alert.id}
                  alert={alert}
                  canDismiss={session.permissions.dismiss_alerts}
                  onDismiss={(id) => void dismiss(id)}
                />
              ))}
            </ul>
          )}
        </section>
      </div>
    );
  }

  return (
    <section className="gb-card">
      <div className="gb-card-head">
        <h2>Agents</h2>
        <button className="gb-btn gb-btn-ghost" type="button" onClick={() => void loadList()}>
          Refresh
        </button>
      </div>
      {loading ? (
        <p className="gb-muted">Loading agents...</p>
      ) : agents.length === 0 ? (
        <p className="gb-muted">No agents enrolled yet.</p>
      ) : (
        <div className="gb-table-wrap">
          <table className="gb-table">
            <thead>
              <tr>
                <th>Agent</th>
                <th>Health</th>
                <th>Last seen</th>
                <th>Version</th>
                <th>Encryption</th>
                <th>Alerts</th>
              </tr>
            </thead>
            <tbody>
              {agents.map((agent) => (
                <tr key={agent.id} className="gb-row-link" onClick={() => onSelect(agent.id)}>
                  <td>
                    <div className="gb-strong">{agent.name}</div>
                    <div className="gb-muted gb-small">
                      {agent.machine_name || "Unknown machine"}
                    </div>
                  </td>
                  <td>
                    <span className="gb-health">
                      <StatusDot tone={healthTone(agent)} />
                      {healthLabel(agent)}
                    </span>
                  </td>
                  <td>{formatDate(agent.last_seen_at)}</td>
                  <td>{agent.app_version || "Unknown"}</td>
                  <td>{encryptionLabel(agent.encryption_enabled)}</td>
                  <td>{agent.alert_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function AlertsPage({
  session,
  onError,
}: {
  session: ActiveSession;
  onError: (err: unknown) => void;
}) {
  const [alerts, setAlerts] = useState<AgentAlert[]>([]);
  const [includeDismissed, setIncludeDismissed] = useState(false);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      setAlerts(await api.alerts(includeDismissed));
    } catch (err) {
      onError(err);
    } finally {
      setLoading(false);
    }
  }, [includeDismissed, onError]);

  useEffect(() => {
    void load();
  }, [load]);

  const dismiss = async (id: number) => {
    try {
      await api.dismissAlert(id);
      await load();
    } catch (err) {
      onError(err);
    }
  };

  const dismissAll = async () => {
    try {
      await api.dismissAllAlerts();
      await load();
    } catch (err) {
      onError(err);
    }
  };

  return (
    <section className="gb-card">
      <div className="gb-card-head">
        <h2>Alerts</h2>
        <div className="gb-actions">
          <label className="gb-check">
            <input
              type="checkbox"
              checked={includeDismissed}
              onChange={(e) => setIncludeDismissed(e.target.checked)}
            />
            <span>Show dismissed</span>
          </label>
          {session.permissions.dismiss_alerts ? (
            <button className="gb-btn gb-btn-ghost" type="button" onClick={() => void dismissAll()}>
              Dismiss all
            </button>
          ) : null}
        </div>
      </div>
      {loading ? (
        <p className="gb-muted">Loading alerts...</p>
      ) : alerts.length === 0 ? (
        <p className="gb-muted">{includeDismissed ? "No alerts recorded." : "No open alerts."}</p>
      ) : (
        <ul className="gb-alert-list">
          {alerts.map((alert) => (
            <AlertRow
              key={alert.id}
              alert={alert}
              canDismiss={session.permissions.dismiss_alerts}
              onDismiss={(id) => void dismiss(id)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function UsersPage({ onError }: { onError: (err: unknown) => void }) {
  const [users, setUsers] = useState<ConsoleUser[]>([]);
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("viewer");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      setUsers(await api.users());
    } catch (err) {
      onError(err);
    } finally {
      setLoading(false);
    }
  }, [onError]);

  useEffect(() => {
    void load();
  }, [load]);

  const create = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setMessage(null);
    try {
      const created = await api.createUser({
        username: username.trim(),
        display_name: displayName.trim(),
        password,
        role,
      });
      setMessage(`User ${created.username} created.`);
      setUsername("");
      setDisplayName("");
      setPassword("");
      setRole("viewer");
      await load();
    } catch (err) {
      setError(errorText(err));
    }
  };

  const patch = async (
    id: number,
    payload: { role?: string; disabled?: boolean; password?: string }
  ) => {
    setError(null);
    setMessage(null);
    try {
      await api.updateUser(id, payload);
      await load();
    } catch (err) {
      setError(errorText(err));
    }
  };

  const resetPassword = (user: ConsoleUser) => {
    const next = window.prompt(`New password for ${user.username} (at least 12 characters):`);
    if (!next) return;
    void patch(user.id, { password: next });
  };

  const resetMfa = async (user: ConsoleUser) => {
    setError(null);
    setMessage(null);
    try {
      await api.resetUserMfa(user.id);
      setMessage(`MFA reset for ${user.username}. They must set it up again at next sign in.`);
      await load();
    } catch (err) {
      setError(errorText(err));
    }
  };

  return (
    <div className="gb-stack-lg">
      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Add user</h2>
        </div>
        <form className="gb-form-grid" onSubmit={create}>
          <Field label="User name">
            <input value={username} onChange={(e) => setUsername(e.target.value)} required />
          </Field>
          <Field label="Display name">
            <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
          </Field>
          <Field label="Password" hint="At least 12 characters.">
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
              required
            />
          </Field>
          <Field label="Role">
            <select value={role} onChange={(e) => setRole(e.target.value)}>
              <option value="viewer">Viewer</option>
              <option value="operator">Operator</option>
              <option value="admin">Admin</option>
            </select>
          </Field>
          <div className="gb-form-actions">
            <button className="gb-btn gb-btn-primary" type="submit">
              Add user
            </button>
          </div>
        </form>
        {message ? <Notice tone="ok">{message}</Notice> : null}
        {error ? <Notice tone="error">{error}</Notice> : null}
      </section>

      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Users</h2>
        </div>
        {loading ? (
          <p className="gb-muted">Loading users...</p>
        ) : (
          <div className="gb-table-wrap">
            <table className="gb-table">
              <thead>
                <tr>
                  <th>User</th>
                  <th>Role</th>
                  <th>Status</th>
                  <th>MFA</th>
                  <th>Last sign in</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {users.map((user) => (
                  <tr key={user.id}>
                    <td>
                      <div className="gb-strong">{user.username}</div>
                      <div className="gb-muted gb-small">{user.display_name}</div>
                    </td>
                    <td>
                      <select
                        aria-label={`Role for ${user.username}`}
                        value={user.role}
                        onChange={(e) => void patch(user.id, { role: e.target.value })}
                      >
                        <option value="viewer">Viewer</option>
                        <option value="operator">Operator</option>
                        <option value="admin">Admin</option>
                      </select>
                    </td>
                    <td>
                      <span className="gb-health">
                        <StatusDot tone={user.disabled ? "error" : "ok"} />
                        {user.disabled ? "Disabled" : "Active"}
                      </span>
                    </td>
                    <td>{user.oidc ? "SSO" : user.mfa_enabled ? "Enabled" : "Not set"}</td>
                    <td>{formatDate(user.last_login_at)}</td>
                    <td>
                      <div className="gb-actions">
                        <button
                          className="gb-btn gb-btn-ghost"
                          type="button"
                          onClick={() => void patch(user.id, { disabled: !user.disabled })}
                        >
                          {user.disabled ? "Enable" : "Disable"}
                        </button>
                        {!user.oidc ? (
                          <button
                            className="gb-btn gb-btn-ghost"
                            type="button"
                            onClick={() => resetPassword(user)}
                          >
                            Reset password
                          </button>
                        ) : null}
                        {!user.oidc && user.mfa_enabled ? (
                          <button
                            className="gb-btn gb-btn-ghost"
                            type="button"
                            onClick={() => void resetMfa(user)}
                          >
                            Reset MFA
                          </button>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

function SecurityPage({
  session,
  onMfaEnabled,
}: {
  session: ActiveSession;
  onMfaEnabled: () => void;
}) {
  return (
    <div className="gb-stack-lg">
      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Multi-factor authentication</h2>
        </div>
        {session.user.oidc ? (
          <p className="gb-muted">
            This account signs in through SSO. Manage multi-factor authentication with your identity
            provider.
          </p>
        ) : session.user.mfa_enabled ? (
          <p className="gb-muted">
            Authenticator MFA is enabled for this account. Keep your recovery codes somewhere safe.
            An admin can reset MFA if you lose both your authenticator app and recovery codes.
          </p>
        ) : (
          <>
            <p className="gb-muted">
              Protect this account with an authenticator app such as Google Authenticator, Microsoft
              Authenticator or 1Password.
            </p>
            <MfaSetupPanel onDone={onMfaEnabled} />
          </>
        )}
      </section>
    </div>
  );
}

function EnrollmentPage({ onError }: { onError: (err: unknown) => void }) {
  const [codes, setCodes] = useState<EnrollmentCode[]>([]);
  const [label, setLabel] = useState("");
  const [minutes, setMinutes] = useState(60);
  const [newCode, setNewCode] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      setCodes(await api.enrollmentCodes());
    } catch (err) {
      onError(err);
    } finally {
      setLoading(false);
    }
  }, [onError]);

  useEffect(() => {
    void load();
  }, [load]);

  const create = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setMessage(null);
    try {
      const created = await api.createEnrollmentCode(label.trim(), Number(minutes));
      setNewCode(created.code || null);
      setLabel("");
      setMessage("Enrollment code created. Copy it now. It is shown only once.");
      await load();
    } catch (err) {
      setError(errorText(err));
    }
  };

  const copy = async () => {
    if (!newCode) return;
    try {
      await navigator.clipboard.writeText(newCode);
      setMessage("Code copied.");
    } catch {
      setMessage("Could not copy automatically. Select the code and copy it.");
    }
  };

  const codeState = (code: EnrollmentCode): string => {
    if (code.used_at) return "Used";
    if (code.expires_at && new Date(code.expires_at).getTime() < Date.now()) return "Expired";
    return "Ready";
  };

  return (
    <div className="gb-stack-lg">
      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Create enrollment code</h2>
        </div>
        <p className="gb-muted">
          Create a one-time code. Enter it on the PC in GhostBackup Settings to enroll that agent.
        </p>
        <form className="gb-form-grid" onSubmit={create}>
          <Field label="Label" hint="For example: Front desk PC.">
            <input value={label} onChange={(e) => setLabel(e.target.value)} />
          </Field>
          <Field label="Expires in minutes">
            <input
              type="number"
              min={5}
              max={1440}
              value={minutes}
              onChange={(e) => setMinutes(Number(e.target.value))}
              required
            />
          </Field>
          <div className="gb-form-actions">
            <button className="gb-btn gb-btn-primary" type="submit">
              Create code
            </button>
          </div>
        </form>
        {newCode ? (
          <div className="gb-code-box">
            <span className="gb-code">{newCode}</span>
            <button className="gb-btn gb-btn-ghost" type="button" onClick={() => void copy()}>
              <ConsoleIcon name="copy" size={15} />
              Copy code
            </button>
          </div>
        ) : null}
        {message ? <Notice tone="ok">{message}</Notice> : null}
        {error ? <Notice tone="error">{error}</Notice> : null}
      </section>

      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Enrollment codes</h2>
        </div>
        {loading ? (
          <p className="gb-muted">Loading codes...</p>
        ) : codes.length === 0 ? (
          <p className="gb-muted">No enrollment codes yet.</p>
        ) : (
          <div className="gb-table-wrap">
            <table className="gb-table">
              <thead>
                <tr>
                  <th>Label</th>
                  <th>Created</th>
                  <th>Expires</th>
                  <th>State</th>
                </tr>
              </thead>
              <tbody>
                {codes.map((code) => (
                  <tr key={code.id}>
                    <td>{code.label || "No label"}</td>
                    <td>{formatDate(code.created_at)}</td>
                    <td>{formatDate(code.expires_at)}</td>
                    <td>{codeState(code)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

function SmtpPage({ onError }: { onError: (err: unknown) => void }) {
  const [settings, setSettings] = useState<SmtpSettings | null>(null);
  const [recipients, setRecipients] = useState("");
  const [password, setPassword] = useState("");
  const [clearPassword, setClearPassword] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .getSmtp()
      .then((data) => {
        setSettings(data);
        setRecipients(data.recipients.join(", "));
      })
      .catch(onError);
  }, [onError]);

  if (!settings) return <div className="gb-muted">Loading SMTP settings...</div>;

  const update = (patch: Partial<SmtpSettings>) => {
    setSettings({ ...settings, ...patch });
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setMessage(null);
    setBusy(true);
    try {
      const cleanRecipients = recipients
        .split(/[\s,;]+/)
        .map((item) => item.trim())
        .filter(Boolean);
      const saved = await api.updateSmtp({
        enabled: settings.enabled,
        host: settings.host.trim(),
        port: Number(settings.port),
        use_tls: settings.use_tls,
        use_ssl: settings.use_ssl,
        user: settings.user.trim(),
        from_address: settings.from_address.trim(),
        recipients: cleanRecipients,
        password: password || undefined,
        clear_password: clearPassword,
      });
      setSettings(saved);
      setRecipients(saved.recipients.join(", "));
      setPassword("");
      setClearPassword(false);
      setMessage("SMTP settings saved.");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    setError(null);
    setMessage(null);
    setBusy(true);
    try {
      const result = await api.testSmtp();
      setMessage(result.message);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="gb-card">
      <div className="gb-card-head">
        <h2>Email alerts (SMTP)</h2>
      </div>
      <p className="gb-muted">
        New error and critical alerts from agents are sent to these recipients. The password is
        stored encrypted and never shown again.
      </p>
      <form className="gb-form-grid" onSubmit={save}>
        <Field label="Send email alerts">
          <label className="gb-check">
            <input
              type="checkbox"
              checked={settings.enabled}
              onChange={(e) => update({ enabled: e.target.checked })}
            />
            <span>Enabled</span>
          </label>
        </Field>
        <Field label="SMTP host">
          <input value={settings.host} onChange={(e) => update({ host: e.target.value })} />
        </Field>
        <Field label="Port">
          <input
            type="number"
            min={1}
            max={65535}
            value={settings.port}
            onChange={(e) => update({ port: Number(e.target.value) })}
          />
        </Field>
        <Field label="User name">
          <input value={settings.user} onChange={(e) => update({ user: e.target.value })} />
        </Field>
        <Field label="From address">
          <input
            value={settings.from_address}
            onChange={(e) => update({ from_address: e.target.value })}
          />
        </Field>
        <Field
          label="Password"
          hint={
            settings.has_password
              ? "A password is saved. Leave blank to keep it."
              : "No password saved."
          }
        >
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="off"
          />
        </Field>
        <Field label="Recipients" hint="Separate addresses with commas or new lines.">
          <textarea rows={2} value={recipients} onChange={(e) => setRecipients(e.target.value)} />
        </Field>
        <Field label="Connection security">
          <div className="gb-actions">
            <label className="gb-check">
              <input
                type="checkbox"
                checked={settings.use_tls}
                onChange={(e) => update({ use_tls: e.target.checked })}
              />
              <span>STARTTLS</span>
            </label>
            <label className="gb-check">
              <input
                type="checkbox"
                checked={settings.use_ssl}
                onChange={(e) => update({ use_ssl: e.target.checked })}
              />
              <span>SSL/TLS</span>
            </label>
            {settings.has_password ? (
              <label className="gb-check">
                <input
                  type="checkbox"
                  checked={clearPassword}
                  onChange={(e) => setClearPassword(e.target.checked)}
                />
                <span>Clear saved password</span>
              </label>
            ) : null}
          </div>
        </Field>
        <div className="gb-form-actions">
          <button className="gb-btn gb-btn-primary" type="submit" disabled={busy}>
            Save settings
          </button>
          <button
            className="gb-btn gb-btn-ghost"
            type="button"
            onClick={() => void test()}
            disabled={busy}
          >
            Send test email
          </button>
        </div>
      </form>
      {message ? <Notice tone="ok">{message}</Notice> : null}
      {error ? <Notice tone="error">{error}</Notice> : null}
    </section>
  );
}

function AuditPage({ onError }: { onError: (err: unknown) => void }) {
  const [entries, setEntries] = useState<AuditEntry[]>([]);
  const [outbox, setOutbox] = useState<EmailOutboxEntry[]>([]);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const [auditRows, outboxRows] = await Promise.all([api.audit(100), api.outbox()]);
      setEntries(auditRows);
      setOutbox(outboxRows);
    } catch (err) {
      onError(err);
    } finally {
      setLoading(false);
    }
  }, [onError]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="gb-stack-lg">
      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Audit log</h2>
          <button className="gb-btn gb-btn-ghost" type="button" onClick={() => void load()}>
            Refresh
          </button>
        </div>
        {loading ? (
          <p className="gb-muted">Loading audit log...</p>
        ) : entries.length === 0 ? (
          <p className="gb-muted">No audit entries yet.</p>
        ) : (
          <div className="gb-table-wrap">
            <table className="gb-table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Actor</th>
                  <th>Action</th>
                  <th>Target</th>
                  <th>Detail</th>
                  <th>IP</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((entry) => (
                  <tr key={entry.id}>
                    <td>{formatDate(entry.created_at)}</td>
                    <td>{entry.actor_name || "System"}</td>
                    <td>{entry.action}</td>
                    <td>{entry.target}</td>
                    <td className="gb-small">{entry.detail}</td>
                    <td className="gb-small">{entry.ip_address}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="gb-card">
        <div className="gb-card-head">
          <h2>Email outbox</h2>
        </div>
        {outbox.length === 0 ? (
          <p className="gb-muted">No alert emails queued.</p>
        ) : (
          <div className="gb-table-wrap">
            <table className="gb-table">
              <thead>
                <tr>
                  <th>Created</th>
                  <th>Subject</th>
                  <th>Recipients</th>
                  <th>Status</th>
                  <th>Attempts</th>
                  <th>Last error</th>
                </tr>
              </thead>
              <tbody>
                {outbox.map((row) => (
                  <tr key={row.id}>
                    <td>{formatDate(row.created_at)}</td>
                    <td>{row.subject}</td>
                    <td>{row.recipients.join(", ")}</td>
                    <td>{row.status}</td>
                    <td>{row.attempts}</td>
                    <td className="gb-small">{row.last_error || ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

// ── Shell ────────────────────────────────────────────────────────────────────

const NAV: { screen: Screen; label: string; icon: ConsoleIconName; adminOnly?: boolean }[] = [
  { screen: "overview", label: "Overview", icon: "overview" },
  { screen: "agents", label: "Agents", icon: "agents" },
  { screen: "alerts", label: "Alerts", icon: "alerts" },
  { screen: "security", label: "Security", icon: "security" },
  { screen: "users", label: "Users", icon: "users", adminOnly: true },
  { screen: "enrollment", label: "Enrollment", icon: "enrollment", adminOnly: true },
  { screen: "smtp", label: "Email alerts", icon: "smtp", adminOnly: true },
  { screen: "audit", label: "Audit", icon: "audit", adminOnly: true },
];

const SCREEN_TITLES: Record<Screen, string> = {
  overview: "Overview",
  agents: "Agents",
  alerts: "Alerts",
  security: "Security",
  users: "Users",
  enrollment: "Enrollment",
  smtp: "Email alerts",
  audit: "Audit and outbox",
};

function ConsoleShell({
  session,
  onLogout,
  onMfaEnabled,
}: {
  session: ActiveSession;
  onLogout: (err?: unknown) => void;
  onMfaEnabled: () => void;
}) {
  const [screen, setScreen] = useState<Screen>("overview");
  const [selectedAgent, setSelectedAgent] = useState<number | null>(null);
  const [pageError, setPageError] = useState<string | null>(null);

  const handleError = useCallback(
    (err: unknown) => {
      if (isUnauthorized(err)) {
        onLogout(err);
        return;
      }
      setPageError(errorText(err));
    },
    [onLogout]
  );

  const navItems = useMemo(
    () =>
      NAV.filter((item) => {
        if (!item.adminOnly) return true;
        if (item.screen === "users") return session.permissions.manage_users;
        if (item.screen === "enrollment") return session.permissions.manage_enrollment;
        if (item.screen === "smtp") return session.permissions.manage_smtp;
        if (item.screen === "audit") return session.permissions.view_audit;
        return false;
      }),
    [session.permissions]
  );

  useEffect(() => {
    if (!navItems.some((item) => item.screen === screen)) {
      setScreen("overview");
    }
  }, [navItems, screen]);

  const open = (next: Screen) => {
    setPageError(null);
    setScreen(next);
    if (next !== "agents") setSelectedAgent(null);
  };

  return (
    <div className="gb-shell">
      <aside className="gb-sidebar">
        <div className="gb-side-brand">
          <LogoMark size={26} />
          <div>
            <div className="gb-side-title">GhostBackup</div>
            <div className="gb-side-sub">Central Console</div>
          </div>
        </div>
        <nav className="gb-nav" aria-label="Console sections">
          {navItems.map((item) => (
            <button
              key={item.screen}
              type="button"
              className={`gb-nav-item ${screen === item.screen ? "is-active" : ""}`}
              onClick={() => open(item.screen)}
              aria-current={screen === item.screen ? "page" : undefined}
            >
              <ConsoleIcon name={item.icon} size={18} />
              <span>{item.label}</span>
            </button>
          ))}
        </nav>
        <div className="gb-side-foot">
          <div className="gb-side-user">
            <div className="gb-strong">{session.user.display_name || session.user.username}</div>
            <div className="gb-side-sub">{session.user.role}</div>
          </div>
          <button
            className="gb-btn gb-btn-ghost gb-btn-full"
            type="button"
            onClick={() => onLogout()}
          >
            <ConsoleIcon name="logout" size={16} />
            Sign out
          </button>
        </div>
      </aside>

      <main className="gb-main">
        <header className="gb-topbar">
          <h1>{SCREEN_TITLES[screen]}</h1>
        </header>
        <div className="gb-content">
          {pageError ? <Notice tone="error">{pageError}</Notice> : null}
          {screen === "overview" ? (
            <OverviewPage
              session={session}
              onSelectAgent={(id) => {
                setSelectedAgent(id);
                setScreen("agents");
              }}
              onError={handleError}
              onOpenAlerts={() => open("alerts")}
            />
          ) : null}
          {screen === "agents" ? (
            <AgentsPage
              session={session}
              selectedId={selectedAgent}
              onSelect={setSelectedAgent}
              onError={handleError}
            />
          ) : null}
          {screen === "alerts" ? <AlertsPage session={session} onError={handleError} /> : null}
          {screen === "security" ? (
            <SecurityPage session={session} onMfaEnabled={onMfaEnabled} />
          ) : null}
          {screen === "users" ? <UsersPage onError={handleError} /> : null}
          {screen === "enrollment" ? <EnrollmentPage onError={handleError} /> : null}
          {screen === "smtp" ? <SmtpPage onError={handleError} /> : null}
          {screen === "audit" ? <AuditPage onError={handleError} /> : null}
        </div>
      </main>
    </div>
  );
}

// ── Root ─────────────────────────────────────────────────────────────────────

export default function ConsoleApp() {
  const [booting, setBooting] = useState(true);
  const [needsSetup, setNeedsSetup] = useState(false);
  const [session, setSession] = useState<ActiveSession | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const boot = async () => {
      try {
        const hash = window.location.hash.replace(/^#/, "");
        let oidcCode = "";
        if (hash) {
          const fragment = new URLSearchParams(hash);
          const oidcError = fragment.get("oidc_error");
          const codeFromProvider = fragment.get("oidc_code");
          if (oidcError || codeFromProvider) {
            window.history.replaceState(
              null,
              "",
              window.location.pathname + window.location.search
            );
          }
          if (oidcError) setBootError(oidcError);
          if (codeFromProvider) oidcCode = codeFromProvider;
        }
        if (oidcCode) {
          try {
            const result = await api.oidcExchange(oidcCode);
            if (!active) return;
            api.setToken(result.token);
            setSession({ user: result.user, permissions: result.permissions });
            return;
          } catch (err) {
            if (active) setBootError(errorText(err));
          }
        }
        const status = await api.setupStatus();
        if (!active) return;
        if (status.needs_setup) {
          setNeedsSetup(true);
          return;
        }
        if (api.getToken()) {
          try {
            const me = await api.me();
            if (active) setSession({ user: me.user, permissions: me.permissions });
          } catch (err) {
            if (!isUnauthorized(err)) {
              if (active) setBootError(errorText(err));
            }
            api.setToken("");
          }
        }
      } catch (err) {
        if (active) setBootError(errorText(err));
      } finally {
        if (active) setBooting(false);
      }
    };
    void boot();
    return () => {
      active = false;
    };
  }, []);

  const logout = useCallback((err?: unknown) => {
    if (!isUnauthorized(err)) {
      void api.logout().catch(() => undefined);
    }
    api.setToken("");
    setSession(null);
    setBootError(null);
  }, []);

  const markMfaEnabled = useCallback(() => {
    setSession((current) =>
      current ? { ...current, user: { ...current.user, mfa_enabled: true } } : current
    );
  }, []);

  if (booting) {
    return (
      <main className="gb-auth-wrap">
        <div className="gb-boot">
          <LogoMark size={32} />
          <span>Starting console...</span>
        </div>
      </main>
    );
  }

  if (needsSetup) {
    return (
      <SetupScreen
        onDone={(next) => {
          setNeedsSetup(false);
          setSession(next);
        }}
      />
    );
  }

  if (!session) {
    return (
      <>
        {bootError ? (
          <div className="gb-boot-error">
            <Notice tone="error">{bootError}</Notice>
          </div>
        ) : null}
        <LoginScreen onDone={setSession} />
      </>
    );
  }

  if (session.user.role === "admin" && !session.user.mfa_enabled && !session.user.oidc) {
    return <MfaRequiredScreen onDone={markMfaEnabled} />;
  }

  return <ConsoleShell session={session} onLogout={logout} onMfaEnabled={markMfaEnabled} />;
}
