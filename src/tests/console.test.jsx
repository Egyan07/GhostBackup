import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  getToken: vi.fn(),
  setToken: vi.fn(),
  setupStatus: vi.fn(),
  setup: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
  me: vi.fn(),
  sso: vi.fn(),
  oidcExchange: vi.fn(),
  mfaSetup: vi.fn(),
  mfaVerify: vi.fn(),
  overview: vi.fn(),
  agents: vi.fn(),
  agent: vi.fn(),
  deleteAgent: vi.fn(),
  rotateAgentToken: vi.fn(),
  alerts: vi.fn(),
  dismissAlert: vi.fn(),
  dismissAllAlerts: vi.fn(),
  users: vi.fn(),
  createUser: vi.fn(),
  updateUser: vi.fn(),
  resetUserMfa: vi.fn(),
  enrollmentCodes: vi.fn(),
  createEnrollmentCode: vi.fn(),
  getSmtp: vi.fn(),
  updateSmtp: vi.fn(),
  testSmtp: vi.fn(),
  audit: vi.fn(),
  outbox: vi.fn(),
}));

vi.mock("../console/api", () => {
  class ApiError extends Error {
    status;
    constructor(status, message) {
      super(message);
      this.status = status;
    }
  }
  return { default: apiMocks, ApiError };
});

import ConsoleApp from "../console/ConsoleApp";

const PERMS_ADMIN = {
  manage_users: true,
  manage_enrollment: true,
  manage_smtp: true,
  view_audit: true,
  dismiss_alerts: true,
  remove_agents: true,
};

const PERMS_VIEWER = {
  manage_users: false,
  manage_enrollment: false,
  manage_smtp: false,
  view_audit: false,
  dismiss_alerts: false,
  remove_agents: false,
};

const PERMS_OPERATOR = {
  ...PERMS_VIEWER,
  dismiss_alerts: true,
};

const AGENT = {
  id: 4,
  name: "Front Desk PC",
  machine_name: "DESKTOP-01",
  app_version: "3.4.3",
  enrolled_at: "2026-12-20T09:00:00+00:00",
  last_seen_at: "2026-12-22T10:00:00+00:00",
  disk_total_bytes: 1000,
  disk_free_bytes: 250,
  disk_free_percent: 25,
  encryption_enabled: true,
  backups_paused: false,
  alert_count: 1,
  last_run_id: 7,
  last_run_started_at: "2026-12-22T09:50:00+00:00",
  last_run_finished_at: "2026-12-22T09:55:00+00:00",
  last_run_status: "success",
  last_run_files_transferred: 12,
  last_run_files_skipped: 2,
  last_run_files_failed: 0,
  last_run_bytes_transferred: 4096,
  last_run_duration_seconds: 120,
  online: true,
  health: "ok",
};

const OVERVIEW = {
  generated_at: "2026-12-22T10:00:00+00:00",
  counts: { agents: 1, online: 1, offline: 0, healthy: 1, open_alerts: 1 },
  agents: [AGENT],
  alerts: [
    {
      id: 9,
      agent_id: 4,
      agent_name: "Front Desk PC",
      local_alert_id: 1,
      level: "critical",
      title: "Backup drive is low on space",
      created_at: "2026-12-22T09:59:00+00:00",
      received_at: "2026-12-22T10:00:00+00:00",
      dismissed: false,
    },
  ],
};

const SMTP = {
  enabled: true,
  host: "smtp.example.com",
  port: 587,
  use_tls: true,
  use_ssl: false,
  user: "mailer@example.com",
  from_address: "mailer@example.com",
  recipients: ["ops@example.com"],
  has_password: true,
};

function session(role, permissions, mfaEnabled = true) {
  return {
    token: "tok",
    expires_at: "2026-12-22T22:00:00+00:00",
    user: {
      id: 1,
      username: role,
      display_name: role,
      role,
      disabled: false,
      mfa_enabled: mfaEnabled,
      oidc: false,
      created_at: "2026-12-20T09:00:00+00:00",
      last_login_at: "2026-12-22T09:00:00+00:00",
    },
    permissions,
  };
}

async function bootAs(role, permissions, { token = "tok", mfaEnabled = true } = {}) {
  apiMocks.getToken.mockReturnValue(token);
  apiMocks.setupStatus.mockResolvedValue({ needs_setup: false });
  if (token) {
    apiMocks.me.mockResolvedValue({
      user: session(role, permissions, mfaEnabled).user,
      permissions,
    });
  }
  render(<ConsoleApp />);
  if (token) {
    await screen.findByRole("heading", { name: "Overview" });
  } else {
    await screen.findByRole("heading", { name: "Sign in to the console" });
  }
}

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.getToken.mockReturnValue("");
  apiMocks.setupStatus.mockResolvedValue({ needs_setup: true });
  apiMocks.overview.mockResolvedValue(OVERVIEW);
  apiMocks.agents.mockResolvedValue([AGENT]);
  apiMocks.alerts.mockResolvedValue(OVERVIEW.alerts);
  apiMocks.agent.mockResolvedValue({
    agent: AGENT,
    runs: [
      {
        id: 1,
        local_run_id: 7,
        started_at: "2026-12-22T09:50:00+00:00",
        finished_at: "2026-12-22T09:55:00+00:00",
        status: "success",
        files_transferred: 12,
        files_skipped: 2,
        files_failed: 0,
        bytes_transferred: 4096,
        duration_seconds: 120,
        received_at: "2026-12-22T10:00:00+00:00",
      },
    ],
    alerts: OVERVIEW.alerts,
  });
  apiMocks.users.mockResolvedValue([]);
  apiMocks.sso.mockResolvedValue({ enabled: false, display_name: "SSO" });
  apiMocks.mfaSetup.mockResolvedValue({
    secret: "JBSWY3DPEHPK3PXP",
    otpauth_uri: "otpauth://totp/GhostBackup:admin?secret=JBSWY3DPEHPK3PXP",
    qr_data_uri: "data:image/svg+xml;base64,PHN2Zy8+",
  });
  apiMocks.mfaVerify.mockResolvedValue({
    mfa_enabled: true,
    recovery_codes: ["AAAAA-BBBBB", "CCCCC-DDDDD"],
  });
  apiMocks.resetUserMfa.mockResolvedValue({ mfa_enabled: false });
  apiMocks.enrollmentCodes.mockResolvedValue([]);
  apiMocks.getSmtp.mockResolvedValue(SMTP);
  apiMocks.updateSmtp.mockResolvedValue(SMTP);
  apiMocks.testSmtp.mockResolvedValue({ message: "Test email sent." });
  apiMocks.audit.mockResolvedValue([]);
  apiMocks.outbox.mockResolvedValue([]);
  apiMocks.logout.mockResolvedValue({ message: "Signed out." });
  apiMocks.dismissAlert.mockResolvedValue({ dismissed: 1 });
  apiMocks.dismissAllAlerts.mockResolvedValue({ dismissed: 1 });
  window.confirm = vi.fn(() => true);
  window.prompt = vi.fn(() => "Another long password 1");
});

describe("console first-run setup and login", () => {
  it("creates the first admin and opens the overview", async () => {
    apiMocks.setup.mockResolvedValue(session("admin", PERMS_ADMIN));
    render(<ConsoleApp />);
    await screen.findByRole("heading", { name: "Set up the central console" });
    fireEvent.change(screen.getByLabelText("Setup token"), { target: { value: "setup-123" } });
    fireEvent.change(screen.getByLabelText("Admin user name"), { target: { value: "boss" } });
    fireEvent.change(screen.getByLabelText(/^Password/), {
      target: { value: "CorrectHorseBatteryStaple!" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "CorrectHorseBatteryStaple!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create admin" }));
    await screen.findByRole("heading", { name: "Overview" });
    expect(apiMocks.setup).toHaveBeenCalledWith({
      setup_token: "setup-123",
      username: "boss",
      display_name: "Console Admin",
      password: "CorrectHorseBatteryStaple!",
    });
    expect(apiMocks.setToken).toHaveBeenCalledWith("tok");
  });

  it("validates matching passwords during setup", async () => {
    render(<ConsoleApp />);
    await screen.findByRole("heading", { name: "Set up the central console" });
    fireEvent.change(screen.getByLabelText("Setup token"), { target: { value: "setup-123" } });
    fireEvent.change(screen.getByLabelText(/^Password/), {
      target: { value: "CorrectHorseBatteryStaple!" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "Different long password 1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create admin" }));
    await screen.findByText("Passwords do not match.");
    expect(apiMocks.setup).not.toHaveBeenCalled();
  });

  it("signs in and shows a login error from the API", async () => {
    apiMocks.setupStatus.mockResolvedValue({ needs_setup: false });
    apiMocks.login.mockRejectedValueOnce(new Error("Invalid username or password."));
    render(<ConsoleApp />);
    await screen.findByRole("heading", { name: "Sign in to the console" });
    fireEvent.change(screen.getByLabelText("User name"), { target: { value: "ops" } });
    fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: "wrong password" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByText("Invalid username or password.");

    apiMocks.login.mockResolvedValueOnce(session("operator", PERMS_OPERATOR));
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByRole("heading", { name: "Overview" });
    expect(apiMocks.login).toHaveBeenLastCalledWith("ops", "wrong password");
  });

  it("shows an OIDC sign-in button when SSO is enabled", async () => {
    apiMocks.setupStatus.mockResolvedValue({ needs_setup: false });
    apiMocks.sso.mockResolvedValue({ enabled: true, display_name: "Google" });
    render(<ConsoleApp />);
    await screen.findByRole("heading", { name: "Sign in to the console" });
    const link = await screen.findByRole("link", { name: "Sign in with Google" });
    expect(link.getAttribute("href")).toBe("/api/auth/oidc/start");
  });

  it("shows an SSO error from the redirect", async () => {
    apiMocks.setupStatus.mockResolvedValue({ needs_setup: false });
    window.location.hash = "#oidc_error=This%20email%20domain%20is%20not%20allowed";
    render(<ConsoleApp />);
    await screen.findByText("This email domain is not allowed");
    window.location.hash = "";
  });

  it("asks for an authenticator code before signing in", async () => {
    apiMocks.setupStatus.mockResolvedValue({ needs_setup: false });
    apiMocks.login.mockResolvedValueOnce({ mfa_required: true });
    apiMocks.login.mockResolvedValueOnce(session("admin", PERMS_ADMIN));
    render(<ConsoleApp />);
    await screen.findByRole("heading", { name: "Sign in to the console" });
    fireEvent.change(screen.getByLabelText("User name"), { target: { value: "boss" } });
    fireEvent.change(screen.getByLabelText(/^Password/), {
      target: { value: "CorrectHorseBatteryStaple!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByLabelText(/Authentication code/);
    expect(apiMocks.setToken).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText(/Authentication code/), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Verify and sign in" }));
    await screen.findByRole("heading", { name: "Overview" });
    expect(apiMocks.login).toHaveBeenLastCalledWith("boss", "CorrectHorseBatteryStaple!", "123456");
  });

  it("makes a new admin set up authenticator MFA before the console", async () => {
    apiMocks.setupStatus.mockResolvedValue({ needs_setup: false });
    apiMocks.login.mockResolvedValueOnce(session("admin", PERMS_ADMIN, false));
    render(<ConsoleApp />);
    await screen.findByRole("heading", { name: "Sign in to the console" });
    fireEvent.change(screen.getByLabelText("User name"), { target: { value: "boss" } });
    fireEvent.change(screen.getByLabelText(/^Password/), {
      target: { value: "CorrectHorseBatteryStaple!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByRole("heading", { name: "Set up authenticator MFA" });
    await screen.findByRole("img", { name: "QR code for authenticator setup" });
    await screen.findByText("JBSWY3DPEHPK3PXP");
    fireEvent.change(screen.getByLabelText("6-digit code"), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Enable MFA" }));
    await screen.findByText(/AAAAA-BBBBB/);
    expect(apiMocks.mfaVerify).toHaveBeenCalledWith("123456");
    fireEvent.click(screen.getByRole("button", { name: "I saved these codes" }));
    await screen.findByRole("heading", { name: "Overview" });
  });
});

describe("console roles and agent views", () => {
  it("hides admin sections and dismiss actions from a viewer, and shows agent details", async () => {
    await bootAs("viewer", PERMS_VIEWER);
    await screen.findByText("Front Desk PC");

    const nav = screen.getByRole("navigation", { name: "Console sections" });
    expect(within(nav).queryByRole("button", { name: "Users" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "Enrollment" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "Email alerts" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "Audit" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove agent" })).toBeNull();

    fireEvent.click(within(nav).getByRole("button", { name: "Agents" }));
    await screen.findByRole("heading", { name: "Agents", level: 1 });
    await screen.findByText("Front Desk PC");
    fireEvent.click(screen.getByText("Front Desk PC"));
    await screen.findByText(/version 3\.4\.3/);
    expect(apiMocks.agent).toHaveBeenCalledWith(4);
    expect(screen.getByText("Backup runs")).toBeTruthy();
    expect(screen.getByText(/moved/)).toBeTruthy();
    expect(screen.getByText("Healthy")).toBeTruthy();
  });

  it("shows Unknown encryption for a new agent in the list and detail", async () => {
    const newAgent = {
      ...AGENT,
      last_seen_at: null,
      encryption_enabled: null,
      online: false,
      health: "offline",
    };
    apiMocks.overview.mockResolvedValue({
      ...OVERVIEW,
      agents: [newAgent],
      counts: { ...OVERVIEW.counts, online: 0, healthy: 0 },
    });
    apiMocks.agents.mockResolvedValue([newAgent]);
    apiMocks.agent.mockResolvedValue({ agent: newAgent, runs: [], alerts: [] });
    await bootAs("viewer", PERMS_VIEWER);
    const nav = screen.getByRole("navigation", { name: "Console sections" });
    fireEvent.click(within(nav).getByRole("button", { name: "Agents" }));
    await screen.findByRole("heading", { name: "Agents", level: 1 });
    const name = await screen.findByText("Front Desk PC");
    const row = name.closest("tr");
    expect(row).toBeTruthy();
    expect(within(row).getByText("Unknown")).toBeTruthy();
    fireEvent.click(name);
    await screen.findByText(/version 3\.4\.3/);
    const encLabel = screen.getByText("Encryption");
    expect(encLabel.closest("div")?.textContent).toContain("Unknown");
  });

  it("lets an operator dismiss one alert and all alerts", async () => {
    await bootAs("operator", PERMS_OPERATOR);
    await screen.findByText("Backup drive is low on space");
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(apiMocks.dismissAlert).toHaveBeenCalledWith(9));

    const nav = screen.getByRole("navigation", { name: "Console sections" });
    fireEvent.click(within(nav).getByRole("button", { name: "Alerts" }));
    await screen.findByRole("heading", { name: "Alerts", level: 1 });
    fireEvent.click(screen.getByRole("button", { name: "Dismiss all" }));
    await waitFor(() => expect(apiMocks.dismissAllAlerts).toHaveBeenCalled());
    fireEvent.click(screen.getByLabelText("Show dismissed"));
    await waitFor(() => expect(apiMocks.alerts).toHaveBeenLastCalledWith(true));
  });

  it("lets an admin rotate an agent token and shows the new token once", async () => {
    await bootAs("admin", PERMS_ADMIN);
    const nav = screen.getByRole("navigation", { name: "Console sections" });
    fireEvent.click(within(nav).getByRole("button", { name: "Agents" }));
    await screen.findByText("Front Desk PC");
    fireEvent.click(screen.getByText("Front Desk PC"));
    const rotate = await screen.findByRole("button", { name: "Rotate token" });
    apiMocks.rotateAgentToken.mockResolvedValue({
      agent_id: 4,
      name: "Front Desk PC",
      agent_token: "gba_new_token_value",
    });
    window.confirm = vi.fn().mockReturnValue(true);
    fireEvent.click(rotate);
    await screen.findByText("gba_new_token_value");
    expect(apiMocks.rotateAgentToken).toHaveBeenCalledWith(4);
    expect(screen.queryByRole("button", { name: "Remove agent" })).toBeTruthy();
  });

  it("lets an admin remove an agent and shows the audit screen", async () => {
    await bootAs("admin", PERMS_ADMIN);
    const nav = screen.getByRole("navigation", { name: "Console sections" });
    fireEvent.click(within(nav).getByRole("button", { name: "Agents" }));
    await screen.findByText("Front Desk PC");
    fireEvent.click(screen.getByText("Front Desk PC"));
    await screen.findByRole("button", { name: "Remove agent" });
    apiMocks.deleteAgent.mockResolvedValue({ message: "Agent removed." });
    fireEvent.click(screen.getByRole("button", { name: "Remove agent" }));
    await waitFor(() => expect(apiMocks.deleteAgent).toHaveBeenCalledWith(4));

    fireEvent.click(within(nav).getByRole("button", { name: "Audit" }));
    await waitFor(() => expect(apiMocks.audit).toHaveBeenCalled());
    expect(apiMocks.outbox).toHaveBeenCalled();
    expect(screen.getByText("Email outbox")).toBeTruthy();
  });

  it("signs out and returns to the login screen", async () => {
    await bootAs("viewer", PERMS_VIEWER);
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await screen.findByRole("heading", { name: "Sign in to the console" });
    expect(apiMocks.logout).toHaveBeenCalled();
    expect(apiMocks.setToken).toHaveBeenCalledWith("");
  });

  it("returns to login on a 401 from an API call", async () => {
    apiMocks.getToken.mockReturnValue("tok");
    apiMocks.setupStatus.mockResolvedValue({ needs_setup: false });
    apiMocks.me.mockRejectedValueOnce({ status: 401, message: "Session expired" });
    render(<ConsoleApp />);
    await screen.findByRole("heading", { name: "Sign in to the console" });
    expect(apiMocks.setToken).toHaveBeenCalledWith("");
  });

  it("shows a boot error when the console cannot be reached", async () => {
    apiMocks.setupStatus.mockRejectedValue(new Error("Could not reach the console."));
    render(<ConsoleApp />);
    await screen.findByText("Could not reach the console.");
    expect(screen.getByRole("button", { name: "Sign in" })).toBeTruthy();
  });
});

describe("console admin pages", () => {
  it("creates a user and updates a user role", async () => {
    apiMocks.users.mockResolvedValue([
      {
        ...session("viewer", PERMS_VIEWER).user,
        id: 2,
        username: "view",
        display_name: "Viewer",
      },
    ]);
    apiMocks.createUser.mockResolvedValue({
      ...session("viewer", PERMS_VIEWER).user,
      id: 3,
      username: "newuser",
    });
    apiMocks.updateUser.mockResolvedValue({});
    await bootAs("admin", PERMS_ADMIN);
    const nav = screen.getByRole("navigation", { name: "Console sections" });
    fireEvent.click(within(nav).getByRole("button", { name: "Users" }));
    await screen.findByRole("heading", { name: "Users", level: 1 });
    await screen.findByText("view");

    fireEvent.change(screen.getByLabelText("User name"), { target: { value: "newuser" } });
    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "New User" } });
    fireEvent.change(screen.getByLabelText(/^Password/), {
      target: { value: "CorrectHorseBatteryStaple!" },
    });
    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "operator" } });
    fireEvent.click(screen.getByRole("button", { name: "Add user" }));
    await screen.findByText("User newuser created.");
    expect(apiMocks.createUser).toHaveBeenCalledWith({
      username: "newuser",
      display_name: "New User",
      password: "CorrectHorseBatteryStaple!",
      role: "operator",
    });

    fireEvent.change(screen.getByLabelText("Role for view"), { target: { value: "admin" } });
    await waitFor(() => expect(apiMocks.updateUser).toHaveBeenCalledWith(2, { role: "admin" }));
    fireEvent.click(screen.getByRole("button", { name: "Disable" }));
    await waitFor(() => expect(apiMocks.updateUser).toHaveBeenCalledWith(2, { disabled: true }));
    fireEvent.click(screen.getByRole("button", { name: "Reset password" }));
    await waitFor(() =>
      expect(apiMocks.updateUser).toHaveBeenCalledWith(2, {
        password: "Another long password 1",
      })
    );
    fireEvent.click(screen.getByRole("button", { name: "Reset MFA" }));
    await waitFor(() => expect(apiMocks.resetUserMfa).toHaveBeenCalledWith(2));
  });

  it("lets a non-admin enable optional MFA from Security", async () => {
    await bootAs("operator", PERMS_OPERATOR, { mfaEnabled: false });
    const nav = screen.getByRole("navigation", { name: "Console sections" });
    fireEvent.click(within(nav).getByRole("button", { name: "Security" }));
    await screen.findByRole("heading", { name: "Multi-factor authentication" });
    await screen.findByRole("img", { name: "QR code for authenticator setup" });
    await screen.findByText("JBSWY3DPEHPK3PXP");
    fireEvent.change(screen.getByLabelText("6-digit code"), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Enable MFA" }));
    await screen.findByText(/AAAAA-BBBBB/);
    fireEvent.click(screen.getByRole("button", { name: "I saved these codes" }));
    await screen.findByText(/Authenticator MFA is enabled for this account/);
  });

  it("creates an enrollment code and allows copying it", async () => {
    apiMocks.enrollmentCodes.mockResolvedValue([]);
    apiMocks.createEnrollmentCode.mockResolvedValue({
      id: 1,
      label: "Front desk",
      created_at: "2026-12-22T10:00:00+00:00",
      expires_at: "2026-12-22T11:00:00+00:00",
      used_at: null,
      used_by_agent_id: null,
      code: "ABCD-EFGH-IJKL",
    });
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
    await bootAs("admin", PERMS_ADMIN);
    const nav = screen.getByRole("navigation", { name: "Console sections" });
    fireEvent.click(within(nav).getByRole("button", { name: "Enrollment" }));
    await screen.findByRole("heading", { name: "Create enrollment code" });
    fireEvent.change(screen.getByLabelText(/^Label/), { target: { value: "Front desk" } });
    fireEvent.click(screen.getByRole("button", { name: "Create code" }));
    await screen.findByText("ABCD-EFGH-IJKL");
    fireEvent.click(screen.getByRole("button", { name: "Copy code" }));
    await screen.findByText("Code copied.");
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("ABCD-EFGH-IJKL");
  });

  it("saves SMTP settings and sends a test email", async () => {
    await bootAs("admin", PERMS_ADMIN);
    const nav = screen.getByRole("navigation", { name: "Console sections" });
    fireEvent.click(within(nav).getByRole("button", { name: "Email alerts" }));
    await screen.findByRole("heading", { name: "Email alerts (SMTP)" });
    await waitFor(() => expect(apiMocks.getSmtp).toHaveBeenCalled());
    fireEvent.change(screen.getByLabelText(/^Recipients/), {
      target: { value: "ops@example.com, boss@example.com" },
    });
    fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: "new-secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await screen.findByText("SMTP settings saved.");
    expect(apiMocks.updateSmtp).toHaveBeenCalledWith(
      expect.objectContaining({
        host: "smtp.example.com",
        recipients: ["ops@example.com", "boss@example.com"],
        password: "new-secret",
        clear_password: false,
      })
    );
    fireEvent.click(screen.getByRole("button", { name: "Send test email" }));
    await screen.findByText("Test email sent.");
    expect(apiMocks.testSmtp).toHaveBeenCalled();
  });
});
