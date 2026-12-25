import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";

const apiMocks = vi.hoisted(() => ({
  getConfig: vi.fn(),
  updateSmtp: vi.fn(),
  sendTestEmail: vi.fn(),
  runVerify: vi.fn(),
  runPrune: vi.fn(),
  resetConfig: vi.fn(),
  generateEncryptionKey: vi.fn(),
  watcherStatus: vi.fn(),
}));

vi.mock("../api-client", () => ({
  default: {
    getConfig: apiMocks.getConfig,
    updateSmtp: apiMocks.updateSmtp,
    sendTestEmail: apiMocks.sendTestEmail,
    testSmtp: vi.fn().mockResolvedValue({}),
    runVerify: apiMocks.runVerify,
    runPrune: apiMocks.runPrune,
    resetConfig: apiMocks.resetConfig,
    generateEncryptionKey: apiMocks.generateEncryptionKey,
    ssdStatus: vi.fn().mockResolvedValue({ status: "ok" }),
    watcherStatus: apiMocks.watcherStatus,
    watcherStart: vi.fn().mockResolvedValue({ running: true }),
    watcherStop: vi.fn().mockResolvedValue({ running: false }),
    updateRetention: vi.fn().mockResolvedValue({}),
    verifyBackups: vi.fn().mockResolvedValue({ verified: 0, failed: 0 }),
    drillStatus: vi.fn().mockResolvedValue({
      last_completed: null,
      days_since_last: null,
      next_due: null,
      overdue: false,
      history: [],
    }),
    health: vi.fn().mockResolvedValue({ status: "ok", key_storage: "keyring" }),
  },
}));

import Settings from "../pages/Settings";

const BASE_CFG = {
  encryption_active: true,
  hkdf_salt_active: true,
  smtp: {
    host: "smtp.office365.com",
    port: 587,
    user: "backup@example.com",
    recipients: ["it@example.com"],
  },
  retention: { daily_days: 365, weekly_days: 2555, compliance_years: 7, guard_days: 7 },
};

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.getConfig.mockResolvedValue(BASE_CFG);
  apiMocks.watcherStatus.mockResolvedValue({ running: false, sources: [] });
});

describe("Settings — encryption panel", () => {
  it("shows Encryption Active pill when key is set", async () => {
    render(<Settings />);
    expect(await screen.findByText(/Encryption Active/)).toBeTruthy();
  });

  it("shows warning when encryption is inactive", async () => {
    apiMocks.getConfig.mockResolvedValue({ ...BASE_CFG, encryption_active: false });
    render(<Settings />);
    await waitFor(() => expect(screen.getByText(/GHOSTBACKUP_ENCRYPTION_KEY/)).toBeTruthy());
  });

  it("shows HKDF salt warning when salt is not set", async () => {
    apiMocks.getConfig.mockResolvedValue({ ...BASE_CFG, hkdf_salt_active: false });
    render(<Settings />);
    await waitFor(() => expect(screen.getByText(/GHOSTBACKUP_HKDF_SALT/)).toBeTruthy());
  });

  it("does not show HKDF warning when salt is active", async () => {
    render(<Settings />);
    await screen.findByText(/Encryption Active/);
    expect(screen.queryByText(/GHOSTBACKUP_HKDF_SALT/)).toBeNull();
  });
});

describe("Settings — SMTP panel", () => {
  it("renders SMTP host field with existing value", async () => {
    render(<Settings />);
    const inputs = await screen.findAllByDisplayValue("smtp.office365.com");
    expect(inputs.length).toBeGreaterThan(0);
  });

  it("calls testSmtp when test button is clicked", async () => {
    const testSmtpMock = vi.fn().mockResolvedValue({});
    const { default: api } = await import("../api-client");
    api.testSmtp = testSmtpMock;
    render(<Settings />);
    const btn = await screen.findByText("Send Test Email");
    fireEvent.click(btn);
    await waitFor(() => expect(testSmtpMock).toHaveBeenCalledTimes(1));
  });
});

describe("Settings — current encryption key", () => {
  it("shows the key file path and copies the key", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    window.ghostbackup = {
      getEncryptionKey: vi.fn().mockResolvedValue({
        key: "current-key-xyz",
        envFile: "C:\\Users\\test\\AppData\\Roaming\\ghostbackup\\.env.local",
        packaged: true,
      }),
    };
    try {
      render(<Settings />);
      expect(await screen.findByText(/Key file:/)).toBeTruthy();
      const keyPath = screen.getByText(
        "C:\\Users\\test\\AppData\\Roaming\\ghostbackup\\.env.local"
      );
      expect(keyPath.style.wordBreak).toBe("break-all");
      expect(screen.getByText(/Key file:/).style.whiteSpace).toBe("nowrap");
      fireEvent.click(screen.getByText("Copy Key"));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith("current-key-xyz"));
      fireEvent.click(screen.getByText("Show Key"));
      expect(await screen.findByText("current-key-xyz")).toBeTruthy();
    } finally {
      delete window.ghostbackup;
    }
  });
});

describe("Settings — watcher stopped state", () => {
  it("explains the watcher is stopped when source folders exist", async () => {
    apiMocks.getConfig.mockResolvedValue({
      ...BASE_CFG,
      sources: [{ label: "Docs", path: "/data/docs", enabled: true }],
    });
    render(<Settings />);
    expect(await screen.findByText(/Watcher is stopped/)).toBeTruthy();
    expect(screen.queryByText(/No sources are being watched/)).toBeNull();
  });

  it("shows the add-sources message when no source folders exist", async () => {
    apiMocks.getConfig.mockResolvedValue({ ...BASE_CFG, sources: [] });
    render(<Settings />);
    expect(await screen.findByText(/No sources are being watched/)).toBeTruthy();
  });
});

describe("Settings — Generate New Key", () => {
  it("renders Generate New Key button", async () => {
    render(<Settings />);
    expect(await screen.findByText("Generate New Key")).toBeTruthy();
  });

  it("calls generateEncryptionKey API on click", async () => {
    apiMocks.generateEncryptionKey.mockResolvedValue({ key: "new-key-abc" });
    render(<Settings />);
    fireEvent.click(await screen.findByText("Generate New Key"));
    await waitFor(() => expect(apiMocks.generateEncryptionKey).toHaveBeenCalledTimes(1));
  });
});
