export interface ConsoleUser {
  id: number;
  username: string;
  display_name: string;
  role: "admin" | "operator" | "viewer";
  disabled: boolean;
  mfa_enabled: boolean;
  oidc: boolean;
  created_at: string | null;
  last_login_at: string | null;
}

export interface Permissions {
  manage_users: boolean;
  manage_enrollment: boolean;
  manage_smtp: boolean;
  view_audit: boolean;
  dismiss_alerts: boolean;
  remove_agents: boolean;
}

export interface Session {
  token: string;
  expires_at: string;
  user: ConsoleUser;
  permissions: Permissions;
}

export interface LoginChallenge {
  mfa_required: true;
}

export interface MfaSetup {
  secret: string;
  otpauth_uri: string;
  qr_data_uri: string;
}

export interface AgentView {
  id: number;
  name: string;
  machine_name: string;
  app_version: string;
  enrolled_at: string | null;
  last_seen_at: string | null;
  disk_total_bytes: number | null;
  disk_free_bytes: number | null;
  disk_free_percent: number | null;
  encryption_enabled: boolean | null;
  backups_paused: boolean | null;
  alert_count: number;
  last_run_id: number | null;
  last_run_started_at: string | null;
  last_run_finished_at: string | null;
  last_run_status: string | null;
  last_run_files_transferred: number;
  last_run_files_skipped: number;
  last_run_files_failed: number;
  last_run_bytes_transferred: number;
  last_run_duration_seconds: number;
  last_drill_at: string | null;
  last_drill_status: string | null;
  last_drill_files_checked: number | null;
  last_drill_files_failed: number | null;
  online: boolean;
  health: "offline" | "paused" | "ok" | "warning" | "error" | "interrupted" | "unknown";
}

export interface AgentRun {
  id: number;
  local_run_id: number;
  started_at: string | null;
  finished_at: string | null;
  status: string;
  files_transferred: number;
  files_skipped: number;
  files_failed: number;
  bytes_transferred: number;
  duration_seconds: number;
  received_at: string | null;
}

export interface AgentAlert {
  id: number;
  agent_id: number;
  agent_name?: string;
  local_alert_id: number;
  level: string;
  title: string;
  created_at: string | null;
  received_at: string | null;
  dismissed: boolean;
}

export interface Overview {
  generated_at: string;
  counts: {
    agents: number;
    online: number;
    offline: number;
    healthy: number;
    open_alerts: number;
  };
  agents: AgentView[];
  alerts: AgentAlert[];
}

export interface AgentDetail {
  agent: AgentView;
  runs: AgentRun[];
  alerts: AgentAlert[];
}

export interface EnrollmentCode {
  id: number;
  label: string;
  created_at: string | null;
  expires_at: string | null;
  used_at: string | null;
  used_by_agent_id: number | null;
  code?: string;
}

export interface SmtpSettings {
  enabled: boolean;
  host: string;
  port: number;
  use_tls: boolean;
  use_ssl: boolean;
  user: string;
  from_address: string;
  recipients: string[];
  has_password: boolean;
}

export interface AuditEntry {
  id: number;
  created_at: string | null;
  actor_user_id: number | null;
  actor_name: string;
  action: string;
  target: string;
  detail: string;
  ip_address: string;
}

export interface EmailOutboxEntry {
  id: number;
  created_at: string | null;
  recipients: string[];
  subject: string;
  status: string;
  attempts: number;
  last_error: string | null;
  sent_at: string | null;
}

const TOKEN_KEY = "ghostbackup_console_token";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function readToken(): string {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

function writeToken(token: string): void {
  try {
    if (token) window.sessionStorage.setItem(TOKEN_KEY, token);
    else window.sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    // Session storage can be blocked. The in-memory session still works.
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const token = readToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Could not reach the console. Check the connection.");
  }
  let data: unknown = null;
  const text = await response.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? String((data as { detail: unknown }).detail)
        : `Request failed (HTTP ${response.status}).`;
    throw new ApiError(response.status, detail);
  }
  return data as T;
}

const api = {
  getToken: readToken,
  setToken: writeToken,
  setupStatus: () => request<{ needs_setup: boolean }>("GET", "/setup"),
  setup: (payload: {
    setup_token: string;
    username: string;
    display_name: string;
    password: string;
  }) => request<Session>("POST", "/setup", payload),
  login: (username: string, password: string, code?: string) =>
    request<Session | LoginChallenge>(
      "POST",
      "/auth/login",
      code ? { username, password, code } : { username, password }
    ),
  logout: () => request<{ message: string }>("POST", "/auth/logout"),
  me: () => request<{ user: ConsoleUser; permissions: Permissions }>("GET", "/auth/me"),
  sso: () => request<{ enabled: boolean; display_name: string }>("GET", "/auth/sso"),
  oidcExchange: (code: string) => request<Session>("POST", "/auth/oidc/exchange", { code }),
  mfaSetup: () => request<MfaSetup>("POST", "/auth/mfa/setup"),
  mfaVerify: (code: string) =>
    request<{ mfa_enabled: boolean; recovery_codes: string[] }>("POST", "/auth/mfa/verify", {
      code,
    }),

  overview: () => request<Overview>("GET", "/console/overview"),
  agents: () => request<AgentView[]>("GET", "/console/agents"),
  agent: (id: number) => request<AgentDetail>("GET", `/console/agents/${id}`),
  deleteAgent: (id: number) => request<{ message: string }>("DELETE", `/console/agents/${id}`),
  rotateAgentToken: (id: number) =>
    request<{ agent_id: number; name: string; agent_token: string }>(
      "POST",
      `/console/agents/${id}/rotate-token`
    ),
  alerts: (includeDismissed: boolean) =>
    request<AgentAlert[]>(
      "GET",
      `/console/alerts?include_dismissed=${includeDismissed ? "true" : "false"}`
    ),
  dismissAlert: (id: number) =>
    request<{ dismissed: number }>("POST", `/console/alerts/${id}/dismiss`),
  dismissAllAlerts: () => request<{ dismissed: number }>("POST", "/console/alerts/dismiss-all"),

  users: () => request<ConsoleUser[]>("GET", "/users"),
  createUser: (payload: {
    username: string;
    display_name: string;
    password: string;
    role: string;
  }) => request<ConsoleUser>("POST", "/users", payload),
  updateUser: (
    id: number,
    payload: { display_name?: string; role?: string; disabled?: boolean; password?: string }
  ) => request<ConsoleUser>("PATCH", `/users/${id}`, payload),
  resetUserMfa: (id: number) => request<ConsoleUser>("POST", `/users/${id}/reset-mfa`),

  enrollmentCodes: () => request<EnrollmentCode[]>("GET", "/enrollment-codes"),
  createEnrollmentCode: (label: string, expires_in_minutes: number) =>
    request<EnrollmentCode>("POST", "/enrollment-codes", { label, expires_in_minutes }),

  getSmtp: () => request<SmtpSettings>("GET", "/console/settings/smtp"),
  updateSmtp: (payload: Partial<SmtpSettings> & { password?: string; clear_password?: boolean }) =>
    request<SmtpSettings>("PATCH", "/console/settings/smtp", payload),
  testSmtp: () => request<{ message: string }>("POST", "/console/settings/smtp/test"),
  audit: (limit = 100) => request<AuditEntry[]>("GET", `/console/audit?limit=${limit}`),
  outbox: () => request<EmailOutboxEntry[]>("GET", "/console/email-outbox"),
};

export default api;
