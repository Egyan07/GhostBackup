import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";

const apiMocks = vi.hoisted(() => ({
  getConfig: vi.fn(),
  securityStatus: vi.fn(),
  updateSecurity: vi.fn(),
  resumeBackups: vi.fn(),
  copyOfflineNow: vi.fn(),
  updateSmtp: vi.fn(),
  testSmtp: vi.fn(),
  updateRetention: vi.fn(),
  runPrune: vi.fn(),
  resetConfig: vi.fn(),
  generateEncryptionKey: vi.fn(),
  verifyBackups: vi.fn(),
  ssdStatus: vi.fn(),
  watcherStatus: vi.fn(),
  watcherStart: vi.fn(),
  watcherStop: vi.fn(),
  drillStatus: vi.fn(),
  health: vi.fn(),
}));

vi.mock("../api-client", () => ({ default: apiMocks }));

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
  security: {
    ransomware_guard: true,
    mass_change_guard: true,
    ransom_extensions: true,
    canary_files: true,
    mass_change_percent: 30,
    mass_change_min_files: 25,
  },
  offline: { enabled: true, path: "E:\\GhostBackupOffline", auto_eject: false },
};

const SECURITY_READY = {
  paused: false,
  pause: null,
  engine_available: true,
  canary_filename: ".ghostbackup-canary",
  baseline: { sources: [], total_files: 0, updated_at: null },
  guard: {
    enabled: true,
    mass_change_guard: true,
    ransom_extensions: true,
    canary_files: true,
    mass_change_percent: 30,
    mass_change_min_files: 25,
  },
  offline: {
    enabled: true,
    path: "E:\\GhostBackupOffline",
    auto_eject: false,
    connected: true,
    engine_available: true,
    reason: "",
    copying: false,
    started_at: null,
    last_copy: null,
    last_result: null,
    last_error: null,
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.getConfig.mockResolvedValue(BASE_CFG);
  apiMocks.securityStatus.mockResolvedValue(SECURITY_READY);
  apiMocks.updateSecurity.mockResolvedValue({
    message: "Security settings updated",
    security: SECURITY_READY,
  });
  apiMocks.resumeBackups.mockResolvedValue({
    message: "Backups resumed",
    security: SECURITY_READY,
  });
  apiMocks.copyOfflineNow.mockResolvedValue({ message: "Offline copy started", copying: true });
  apiMocks.ssdStatus.mockResolvedValue({ status: "ok", path: "D:\\GhostBackup" });
  apiMocks.watcherStatus.mockResolvedValue({ running: false, sources: [] });
  apiMocks.drillStatus.mockResolvedValue({ last_completed: null, overdue: false });
  apiMocks.health.mockResolvedValue({ status: "ok", key_storage: "keyring" });
});

describe("Settings — ransomware protection", () => {
  it("renders guard and offline copy settings", async () => {
    render(<Settings />);
    expect(await screen.findByText(/Ransomware protection & offline copy/)).toBeTruthy();
    expect(screen.getByLabelText("Ransomware guard")).toBeTruthy();
    expect(screen.getByLabelText("Mass-change guard")).toBeTruthy();
    expect(screen.getByLabelText("Ransom extension guard")).toBeTruthy();
    expect(screen.getByLabelText("Canary files")).toBeTruthy();
    expect(screen.getByLabelText("Change threshold (%)").value).toBe("30");
    expect(screen.getByLabelText("Minimum files").value).toBe("25");
    expect(screen.getByLabelText("Offline copy folder").value).toBe("E:\\GhostBackupOffline");
    expect(screen.getByLabelText("Copy to offline drive").checked).toBe(true);
    expect(screen.getByText(/Offline drive folder is reachable/)).toBeTruthy();
  });

  it("saves guard and offline settings through the security endpoint", async () => {
    render(<Settings />);
    await screen.findByText(/Ransomware protection & offline copy/);

    fireEvent.click(screen.getByLabelText("Canary files"));
    fireEvent.change(screen.getByLabelText("Change threshold (%)"), { target: { value: "45" } });
    fireEvent.change(screen.getByLabelText("Minimum files"), { target: { value: "10" } });
    fireEvent.change(screen.getByLabelText("Offline copy folder"), {
      target: { value: "F:\\OfflineCopy" },
    });
    fireEvent.change(screen.getByLabelText("Eject drive after copy"), {
      target: { value: "yes" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save security" }));

    await waitFor(() =>
      expect(apiMocks.updateSecurity).toHaveBeenCalledWith(
        expect.objectContaining({
          ransomware_guard: true,
          mass_change_guard: true,
          ransom_extensions: true,
          canary_files: false,
          mass_change_percent: 45,
          mass_change_min_files: 10,
          offline_enabled: true,
          offline_path: "F:\\OfflineCopy",
          offline_auto_eject: true,
        })
      )
    );
    await waitFor(() => expect(screen.getByText("Security settings saved")).toBeTruthy());
  });

  it("shows the pause banner and asks before resuming backups", async () => {
    apiMocks.securityStatus.mockResolvedValue({
      ...SECURITY_READY,
      paused: true,
      pause: {
        paused: true,
        reason: "Canary file is changed in source 'Docs'",
        reasons: ["Canary file is changed in source 'Docs'"],
      },
    });
    render(<Settings />);
    await waitFor(() =>
      expect(screen.getByText(/Backups are paused after a possible ransomware attack/)).toBeTruthy()
    );
    expect(screen.getByText(/Canary file is changed/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Resume backups" }));
    expect(apiMocks.resumeBackups).not.toHaveBeenCalled();
    expect(screen.getByText(/skips the ransomware guard for the next backup/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Yes, resume backups" }));
    await waitFor(() => expect(apiMocks.resumeBackups).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByText("Backups resumed")).toBeTruthy());
    await waitFor(() =>
      expect(screen.queryByText(/Backups are paused after a possible ransomware attack/)).toBeNull()
    );
  });

  it("cancels resume confirmation without calling the API", async () => {
    apiMocks.securityStatus.mockResolvedValue({
      ...SECURITY_READY,
      paused: true,
      pause: {
        paused: true,
        reason: "Canary file is changed in source 'Docs'",
        reasons: ["Canary file is changed in source 'Docs'"],
      },
    });
    render(<Settings />);
    await waitFor(() => screen.getByRole("button", { name: "Resume backups" }));
    fireEvent.click(screen.getByRole("button", { name: "Resume backups" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(apiMocks.resumeBackups).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Resume backups" })).toBeTruthy();
  });

  it("shows the saved baseline summary", async () => {
    apiMocks.securityStatus.mockResolvedValue({
      ...SECURITY_READY,
      baseline: {
        sources: [{ source_label: "Docs", files: 120, updated_at: "2026-12-22T10:00:00+00:00" }],
        total_files: 120,
        updated_at: "2026-12-22T10:00:00+00:00",
      },
    });
    render(<Settings />);
    expect(
      await screen.findByText(
        /Mass-change baseline: 120 files protected, last updated 2026-12-22 10:00 UTC/
      )
    ).toBeTruthy();
  });

  it("starts an offline copy from the card", async () => {
    apiMocks.securityStatus.mockResolvedValueOnce(SECURITY_READY).mockResolvedValue({
      ...SECURITY_READY,
      offline: {
        ...SECURITY_READY.offline,
        last_copy: "2026-12-22T10:00:00+00:00",
        last_result: {
          copied: 3,
          deleted: 1,
          skipped: 2,
          bytes_copied: 2048,
          bytes_human: "2.0 KB",
          ejected: false,
          eject_error: null,
        },
      },
    });
    render(<Settings />);
    const copyButton = await screen.findByRole("button", { name: "Copy now" });
    await waitFor(() => expect(copyButton.disabled).toBe(false));
    fireEvent.click(copyButton);
    await waitFor(() => expect(apiMocks.copyOfflineNow).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByText("Offline copy started")).toBeTruthy());
    await waitFor(() => expect(screen.getByText(/3 copied, 1 removed, 2 skipped/)).toBeTruthy());
  });

  it("disables copy now when the offline drive is not connected", async () => {
    apiMocks.securityStatus.mockResolvedValue({
      ...SECURITY_READY,
      offline: {
        ...SECURITY_READY.offline,
        connected: false,
        reason: "Offline drive is not connected",
      },
    });
    render(<Settings />);
    await waitFor(() => expect(screen.getByText("Offline drive is not connected")).toBeTruthy());
    expect(screen.getByRole("button", { name: "Copy now" }).disabled).toBe(true);
  });
});
