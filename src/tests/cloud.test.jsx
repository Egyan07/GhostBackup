import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";

const apiMocks = vi.hoisted(() => ({
  getConfig: vi.fn(),
  updateConfig: vi.fn(),
  vssStatus: vi.fn(),
  addSite: vi.fn(),
  removeSite: vi.fn(),
  updateSite: vi.fn(),
  startRun: vi.fn(),
  ssdStatus: vi.fn(),
  cloudStatus: vi.fn(),
  updateCloud: vi.fn(),
  testCloud: vi.fn(),
  syncCloud: vi.fn(),
  getRuns: vi.fn(),
  getRun: vi.fn(),
  getRunFiles: vi.fn(),
  restore: vi.fn(),
  getCloudRuns: vi.fn(),
  getCloudRun: vi.fn(),
  getCloudRunFiles: vi.fn(),
  cloudRestore: vi.fn(),
}));

vi.mock("../api-client", () => ({
  default: apiMocks,
}));

vi.mock("../components/StatusPill", () => ({
  default: ({ status }) => <span data-testid="status-pill">{status}</span>,
}));
vi.mock("../components/ErrBanner", () => ({
  default: ({ error, onDismiss }) =>
    error ? (
      <div data-testid="err-banner" onClick={onDismiss}>
        {typeof error === "string" ? error : (error?.message ?? String(error))}
      </div>
    ) : null,
}));
vi.mock("../components/LoadingState", () => ({
  default: () => <div data-testid="loading-state" />,
}));
vi.mock("../components/Icon", () => ({
  default: () => <span />,
}));

import BackupConfig from "../pages/BackupConfig";
import RestoreUI from "../pages/RestoreUI";

const BASE_CONFIG = {
  ssd_path: "D:\\GhostBackup",
  schedule: { time: "08:00", timezone: "Europe/London" },
  performance: { concurrency: 4, max_file_size_gb: 5 },
  backup: {
    verify_checksums: true,
    vss_enabled: false,
    dedup_enabled: true,
    compression_level: 3,
    exclude_patterns: [],
  },
  cloud: {
    enabled: true,
    endpoint: "https://s3.example.com",
    region: "auto",
    bucket: "firm-bucket",
    prefix: "ghostbackup",
    access_key_id: "AKID",
    path_style: true,
    allow_http: false,
    sync_after_backup: true,
  },
  sources: [{ label: "Docs", path: "/data/docs", enabled: true }],
};

const CLOUD_READY = {
  enabled: true,
  configured: true,
  available: true,
  ready: true,
  reason: "",
  encryption_required: true,
  encryption_ok: true,
  engine_available: true,
  endpoint: "https://s3.example.com",
  region: "auto",
  bucket: "firm-bucket",
  prefix: "ghostbackup",
  access_key_id: "AKID",
  has_secret: true,
  path_style: true,
  allow_http: false,
  sync_after_backup: true,
  syncing: false,
  started_at: null,
  last_sync: null,
  last_result: null,
  last_error: null,
};

const LOCAL_RUN = {
  id: 1,
  status: "success",
  started_at: "2025-01-01T03:00:00",
  files_transferred: 10,
  bytes_human: "1 MB",
  folder_summary: { Documents: { files_transferred: 10, files_failed: 0 } },
};

const CLOUD_RUN = {
  id: 7,
  status: "success",
  started_at: "2025-02-01T03:00:00",
  files_transferred: 1,
  bytes_human: "12 KB",
  folder_summary: { Documents: { files_transferred: 1, files_failed: 0 } },
};

const CLOUD_FILE = {
  name: "cloud-client.txt",
  original_path: "/data/docs/cloud-client.txt",
  source_label: "Documents",
  size: 12000,
  backup_path: "cloud/files/run_7/1.json",
};

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.getConfig.mockResolvedValue(BASE_CONFIG);
  apiMocks.updateConfig.mockResolvedValue({});
  apiMocks.vssStatus.mockResolvedValue({
    enabled: false,
    supported: true,
    installed: true,
    available: true,
    reason: "",
  });
  apiMocks.ssdStatus.mockResolvedValue(null);
  apiMocks.cloudStatus.mockResolvedValue(CLOUD_READY);
  apiMocks.updateCloud.mockResolvedValue({
    message: "Cloud settings updated",
    cloud: CLOUD_READY,
  });
  apiMocks.testCloud.mockResolvedValue({ ok: true, message: "Cloud connection OK" });
  apiMocks.syncCloud.mockResolvedValue({ message: "Cloud sync started", syncing: true });
  apiMocks.getRuns.mockResolvedValue([LOCAL_RUN]);
  apiMocks.getRun.mockResolvedValue(LOCAL_RUN);
  apiMocks.getRunFiles.mockResolvedValue([]);
  apiMocks.restore.mockResolvedValue({
    dry_run: true,
    files_to_restore: 1,
    files: [],
    destination: "/tmp/restore",
  });
  apiMocks.getCloudRuns.mockResolvedValue([CLOUD_RUN]);
  apiMocks.getCloudRun.mockResolvedValue(CLOUD_RUN);
  apiMocks.getCloudRunFiles.mockResolvedValue([CLOUD_FILE]);
  apiMocks.cloudRestore.mockResolvedValue({
    dry_run: true,
    files_to_restore: 1,
    files: [{ name: "cloud-client.txt", size: 12000, exists: false }],
    existing_files: 0,
    destination: "C:\\GhostBackup\\Restore",
  });
});

describe("BackupConfig — cloud settings", () => {
  it("saves cloud settings and the secret through the cloud endpoint", async () => {
    render(<BackupConfig />);

    const bucket = await screen.findByLabelText("Bucket");
    const secret = screen.getByLabelText("Secret access key");
    fireEvent.change(bucket, { target: { value: "new-bucket" } });
    fireEvent.change(secret, { target: { value: "new-secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Save cloud" }));

    await waitFor(() =>
      expect(apiMocks.updateCloud).toHaveBeenCalledWith(
        expect.objectContaining({
          enabled: true,
          bucket: "new-bucket",
          prefix: "ghostbackup",
          access_key_id: "AKID",
          sync_after_backup: true,
          secret_access_key: "new-secret",
        })
      )
    );
    await waitFor(() => expect(screen.getByText("Cloud settings updated")).toBeTruthy());
    expect(secret.value).toBe("");
  });

  it("saves settings before testing the connection", async () => {
    render(<BackupConfig />);
    const testButton = await screen.findByRole("button", { name: "Test connection" });
    fireEvent.click(testButton);

    await waitFor(() => expect(apiMocks.updateCloud).toHaveBeenCalled());
    await waitFor(() => expect(apiMocks.testCloud).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText("Cloud connection OK")).toBeTruthy());
  });

  it("starts a manual sync and shows the last sync result", async () => {
    apiMocks.cloudStatus.mockResolvedValueOnce(CLOUD_READY).mockResolvedValue({
      ...CLOUD_READY,
      last_sync: "2026-12-21T10:00:00+00:00",
      last_result: {
        uploaded_chunks: 4,
        uploaded_files: 2,
        uploaded_manifest: true,
        deleted: 1,
        bytes_uploaded: 2048,
        synced_at: "2026-12-21T10:00:00+00:00",
      },
    });
    render(<BackupConfig />);
    const syncButton = await screen.findByRole("button", { name: "Sync now" });
    await waitFor(() => expect(syncButton.disabled).toBe(false));
    fireEvent.click(syncButton);

    await waitFor(() => expect(apiMocks.syncCloud).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText(/Last synced 2026-12-21 10:00:00/)).toBeTruthy());
    expect(screen.getByText(/2 files, 4 chunks uploaded, 1 removed/)).toBeTruthy();
  });

  it("saves the cloud deletion lock window", async () => {
    render(<BackupConfig />);
    const lockDays = await screen.findByLabelText("Keep deleted cloud copies (days)");
    fireEvent.change(lockDays, { target: { value: "45" } });
    fireEvent.click(screen.getByRole("button", { name: "Save cloud" }));

    await waitFor(() =>
      expect(apiMocks.updateCloud).toHaveBeenCalledWith(
        expect.objectContaining({
          lock_days: 45,
        })
      )
    );
  });

  it("shows the cloud reason when encryption is missing", async () => {
    apiMocks.cloudStatus.mockResolvedValue({
      ...CLOUD_READY,
      available: false,
      ready: false,
      encryption_ok: false,
      reason: "Turn on backup encryption before cloud sync",
    });
    render(<BackupConfig />);
    await waitFor(() =>
      expect(screen.getByText("Turn on backup encryption before cloud sync")).toBeTruthy()
    );
    expect(screen.getByRole("button", { name: "Sync now" }).disabled).toBe(true);
  });
});

describe("RestoreUI — cloud source", () => {
  it("lists cloud runs and restores through the cloud endpoint", async () => {
    render(<RestoreUI />);
    const cloudButton = await screen.findByRole("button", { name: "Cloud restore" });
    await waitFor(() => expect(cloudButton.disabled).toBe(false));
    fireEvent.click(cloudButton);

    await waitFor(() => expect(apiMocks.getCloudRuns).toHaveBeenCalledWith(20));
    await waitFor(() => expect(screen.getByText(/Run #7/)).toBeTruthy());
    await waitFor(() => expect(apiMocks.getCloudRun).toHaveBeenCalledWith(7));

    const lib = await screen.findByText("Documents");
    fireEvent.click(lib);
    await waitFor(() => expect(apiMocks.getCloudRunFiles).toHaveBeenCalledWith(7, "Documents"));
    await waitFor(() => expect(screen.getByText("cloud-client.txt")).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: "Run Dry-Run Preview" }));
    await waitFor(() =>
      expect(apiMocks.cloudRestore).toHaveBeenCalledWith(
        expect.objectContaining({
          run_id: 7,
          library: "Documents",
          dry_run: true,
        })
      )
    );
    expect(apiMocks.restore).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(screen.getByText(/Dry-run complete. 1 files would be restored/)).toBeTruthy()
    );
  });

  it("disables cloud restore when cloud is not available", async () => {
    apiMocks.cloudStatus.mockResolvedValue({
      ...CLOUD_READY,
      available: false,
      ready: false,
      reason: "Missing cloud settings: bucket",
    });
    render(<RestoreUI />);
    await waitFor(() => expect(apiMocks.cloudStatus).toHaveBeenCalled());
    const cloudButton = await screen.findByRole("button", { name: "Cloud restore" });
    expect(cloudButton.disabled).toBe(true);
  });
});
