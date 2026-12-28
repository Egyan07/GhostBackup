import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";

const apiMocks = vi.hoisted(() => ({
  updateSite: vi.fn(),
  getConfig: vi.fn(),
  updateConfig: vi.fn(),
  vssStatus: vi.fn(),
  addSite: vi.fn(),
  removeSite: vi.fn(),
  ssdStatus: vi.fn(),
  testSsd: vi.fn(),
}));

vi.mock("../api-client", () => ({
  default: {
    getConfig: apiMocks.getConfig,
    updateSite: apiMocks.updateSite,
    updateConfig: apiMocks.updateConfig,
    vssStatus: apiMocks.vssStatus,
    addSite: apiMocks.addSite,
    removeSite: apiMocks.removeSite,
    startRun: vi.fn(),
    ssdStatus: apiMocks.ssdStatus,
    testSsd: apiMocks.testSsd,
  },
}));

import BackupConfig from "../pages/BackupConfig";

describe("BackupConfig", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.getConfig.mockResolvedValue({
      ssd_path: "",
      schedule: { time: "08:00", timezone: "Europe/London" },
      performance: { concurrency: 4, max_file_size_gb: 5 },
      backup: {
        verify_checksums: true,
        vss_enabled: true,
        dedup_enabled: true,
        compression_level: 3,
        exclude_patterns: [],
      },
      sources: [{ label: "Accounts", path: "/data/accounts", enabled: true }],
    });
    apiMocks.updateConfig.mockResolvedValue({});
    apiMocks.ssdStatus.mockResolvedValue(null);
    apiMocks.vssStatus.mockResolvedValue({
      enabled: true,
      supported: true,
      installed: true,
      available: true,
      reason: "",
      running: true,
      service_version: "0.1.0",
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("uses backend config after adding a source", async () => {
    apiMocks.addSite.mockResolvedValue({
      config: {
        ssd_path: "",
        schedule: { time: "08:00", timezone: "Europe/London" },
        performance: { concurrency: 4, max_file_size_gb: 5 },
        backup: { verify_checksums: true, exclude_patterns: [] },
        sources: [
          { label: "Accounts", path: "/data/accounts", enabled: true },
          { label: "Clients", path: "/data/clients", enabled: true },
        ],
      },
    });

    render(<BackupConfig />);

    fireEvent.click(await screen.findByRole("button", { name: /add folder/i }));
    fireEvent.change(screen.getByPlaceholderText("e.g. Client Documents"), {
      target: { value: "Clients" },
    });
    fireEvent.change(screen.getByPlaceholderText("C:\\Users\\Shared\\Documents"), {
      target: { value: "/data/clients" },
    });
    fireEvent.click(screen.getByText("Add Folder"));

    await waitFor(() => {
      expect(apiMocks.addSite).toHaveBeenCalledWith({
        label: "Clients",
        path: "/data/clients",
        enabled: true,
      });
    });

    await waitFor(() => {
      expect(screen.getByText("Clients")).toBeTruthy();
    });
  });

  it("uses backend config after removing a source", async () => {
    apiMocks.removeSite.mockResolvedValue({
      config: {
        ssd_path: "",
        schedule: { time: "08:00", timezone: "Europe/London" },
        performance: { concurrency: 4, max_file_size_gb: 5 },
        backup: { verify_checksums: true, exclude_patterns: [] },
        sources: [],
      },
    });

    render(<BackupConfig />);

    fireEvent.click(await screen.findByText("Remove"));

    await waitFor(() => {
      expect(apiMocks.removeSite).toHaveBeenCalledWith("Accounts");
    });

    await waitFor(() => {
      expect(screen.getByText(/No source folders added yet/)).toBeTruthy();
    });
  });

  it("shows VSS service status and includes the toggle when saving", async () => {
    render(<BackupConfig />);

    const toggle = await screen.findByRole("checkbox", { name: "Snapshot open files (VSS)" });
    await waitFor(() => expect(screen.getByText(/VSS service ready/)).toBeTruthy());
    fireEvent.click(toggle);
    fireEvent.click(screen.getAllByRole("button", { name: /^Save/ })[0]);

    await waitFor(() =>
      expect(apiMocks.updateConfig).toHaveBeenCalledWith(
        expect.objectContaining({ vss_enabled: false })
      )
    );
  });

  it("includes the dedup toggle when saving", async () => {
    render(<BackupConfig />);

    const toggle = await screen.findByRole("checkbox", {
      name: "Deduplicate and compress backups",
    });
    expect(toggle.checked).toBe(true);
    fireEvent.click(toggle);
    fireEvent.click(screen.getAllByRole("button", { name: /^Save/ })[0]);

    await waitFor(() =>
      expect(apiMocks.updateConfig).toHaveBeenCalledWith(
        expect.objectContaining({ dedup_enabled: false })
      )
    );
  });

  it("refreshes the SSD card after saving a new path", async () => {
    apiMocks.ssdStatus
      .mockResolvedValueOnce({ status: "not_configured", error: "No SSD path set in config" })
      .mockResolvedValue({
        status: "ok",
        path: "E:\\Backup",
        used_gb: 10,
        available_gb: 90,
        total_gb: 100,
      });

    render(<BackupConfig />);

    fireEvent.change(await screen.findByPlaceholderText(/GhostBackup/), {
      target: { value: "E:\\Backup" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.getByText("SSD connected")).toBeTruthy());
    expect(apiMocks.ssdStatus).toHaveBeenCalledTimes(2);
  });

  it("shows 0 as no limit and saves values above 100 GB", async () => {
    apiMocks.getConfig.mockResolvedValue({
      ssd_path: "",
      schedule: { time: "08:00", timezone: "Europe/London" },
      performance: { concurrency: 4, max_file_size_gb: 0 },
      backup: { verify_checksums: true, exclude_patterns: [] },
      sources: [],
    });

    render(<BackupConfig />);

    const input = await screen.findByDisplayValue("0");
    expect(input.max).toBe("");
    fireEvent.change(input, { target: { value: "1024" } });
    fireEvent.click(screen.getAllByRole("button", { name: /^Save/ })[0]);

    await waitFor(() =>
      expect(apiMocks.updateConfig).toHaveBeenCalledWith(
        expect.objectContaining({ max_file_size_gb: 1024 })
      )
    );
  });

  it("saves secondary UNC targets and separate SMB logins", async () => {
    apiMocks.getConfig.mockResolvedValue({
      ssd_path: "\\\\server\\share\\GhostBackup",
      secondary_ssd_path: "\\\\server2\\share2\\Backup2",
      schedule: { time: "08:00", timezone: "Europe/London" },
      performance: { concurrency: 4, max_file_size_gb: 5 },
      backup: { verify_checksums: true, exclude_patterns: [] },
      encryption_active: true,
      sources: [],
    });

    render(<BackupConfig />);

    fireEvent.change(await screen.findByLabelText("Primary SMB username"), {
      target: { value: "alice" },
    });
    fireEvent.change(screen.getByLabelText("Primary SMB password"), {
      target: { value: "secret1" },
    });
    fireEvent.change(screen.getByLabelText("Secondary SMB username"), {
      target: { value: "bob" },
    });
    fireEvent.change(screen.getByLabelText("Secondary SMB password"), {
      target: { value: "secret2" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(apiMocks.updateConfig).toHaveBeenCalledWith(
        expect.objectContaining({
          ssd_path: "\\\\server\\share\\GhostBackup",
          secondary_ssd_path: "\\\\server2\\share2\\Backup2",
          smb_primary_username: "alice",
          smb_primary_password: "secret1",
          smb_secondary_username: "bob",
          smb_secondary_password: "secret2",
        })
      )
    );
  });

  it("tests a saved SMB target connection", async () => {
    apiMocks.getConfig.mockResolvedValue({
      ssd_path: "\\\\server\\share\\GhostBackup",
      smb_primary_username: "alice",
      has_smb_primary_password: true,
      encryption_active: true,
      schedule: { time: "08:00", timezone: "Europe/London" },
      performance: { concurrency: 4, max_file_size_gb: 5 },
      backup: { verify_checksums: true, exclude_patterns: [] },
      sources: [],
    });
    apiMocks.testSsd.mockResolvedValue({ ok: true, message: "Connection OK", status: {} });

    render(<BackupConfig />);

    fireEvent.click(await screen.findByRole("button", { name: "Test primary target connection" }));

    await waitFor(() => expect(apiMocks.testSsd).toHaveBeenCalledWith("primary"));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Connection OK"));
    expect(apiMocks.updateConfig).toHaveBeenCalledWith(
      expect.objectContaining({ smb_primary_username: "alice" })
    );
  });

  it("persists source toggle changes through the API", async () => {
    apiMocks.updateSite.mockResolvedValue({
      source: { label: "Accounts", path: "/data/accounts", enabled: false },
    });

    render(<BackupConfig />);

    const checkboxes = await screen.findAllByRole("checkbox");
    const sourceCheckbox = checkboxes.at(-1);
    fireEvent.click(sourceCheckbox);

    await waitFor(() => {
      expect(apiMocks.updateSite).toHaveBeenCalledWith("Accounts", { enabled: false });
    });

    await waitFor(() => {
      expect(sourceCheckbox.checked).toBe(false);
    });
  });
});
