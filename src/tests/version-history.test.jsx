import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  getVersions: vi.fn(),
  getVersionHistory: vi.fn(),
  restore: vi.fn(),
}));

vi.mock("../api-client", () => ({ default: apiMocks }));

import VersionHistory from "../pages/VersionHistory";

const FILES = [
  {
    file_id: 3,
    run_id: 2,
    source_label: "Clients",
    name: "invoice.xlsx",
    original_path: "/data/Clients/invoice.xlsx",
    size: 2048,
    backed_up_at: "2026-01-02T08:00:00+00:00",
    version_count: 2,
  },
  {
    file_id: 1,
    run_id: 1,
    source_label: "Clients",
    name: "notes.txt",
    original_path: "/data/Clients/notes.txt",
    size: 512,
    backed_up_at: "2026-01-01T08:00:00+00:00",
    version_count: 1,
  },
];

const VERSIONS = [
  {
    file_id: 3,
    run_id: 2,
    source_label: "Clients",
    name: "invoice.xlsx",
    original_path: "/data/Clients/invoice.xlsx",
    size: 2048,
    backed_up_at: "2026-01-02T08:00:00+00:00",
    run_status: "success",
  },
  {
    file_id: 2,
    run_id: 1,
    source_label: "Clients",
    name: "invoice.xlsx",
    original_path: "/data/Clients/invoice.xlsx",
    size: 1024,
    backed_up_at: "2026-01-01T08:00:00+00:00",
    run_status: "success",
  },
];

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.getVersions.mockResolvedValue(FILES);
  apiMocks.getVersionHistory.mockResolvedValue(VERSIONS);
  apiMocks.restore.mockResolvedValue({
    dry_run: true,
    files_to_restore: 1,
    files: [],
    existing_files: 0,
    destination: "C:\\GhostBackup\\Restore",
  });
});

describe("VersionHistory", () => {
  it("lists files and loads versions for the first file", async () => {
    render(<VersionHistory />);
    expect((await screen.findAllByText("invoice.xlsx")).length).toBeGreaterThan(0);
    expect(screen.getByText("notes.txt")).toBeTruthy();
    await waitFor(() =>
      expect(apiMocks.getVersionHistory).toHaveBeenCalledWith(
        "Clients",
        "/data/Clients/invoice.xlsx"
      )
    );
    expect(await screen.findByText("2026-01-02 08:00:00")).toBeTruthy();
    expect(screen.getByText("Latest")).toBeTruthy();
  });

  it("searches versioned files", async () => {
    render(<VersionHistory />);
    await screen.findAllByText("invoice.xlsx");
    const input = screen.getByLabelText("Search versioned files");
    fireEvent.change(input, { target: { value: "invoice" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() =>
      expect(apiMocks.getVersions).toHaveBeenLastCalledWith({
        search: "invoice",
        limit: 200,
      })
    );
  });

  it("previews restore of the selected version", async () => {
    render(<VersionHistory />);
    await screen.findByText("2026-01-02 08:00:00");
    fireEvent.click(screen.getByText("2026-01-01 08:00:00"));
    fireEvent.click(screen.getByRole("button", { name: "Preview restore" }));
    await waitFor(() =>
      expect(apiMocks.restore).toHaveBeenCalledWith(
        expect.objectContaining({
          run_id: 1,
          library: "Clients",
          paths: ["/data/Clients/invoice.xlsx"],
          dry_run: true,
        })
      )
    );
    expect(await screen.findByText(/Dry-run complete/)).toBeTruthy();
  });

  it("restores a version when dry-run is off", async () => {
    apiMocks.restore.mockResolvedValue({
      dry_run: false,
      files_count: 1,
      files_skipped: 0,
      destination: "C:\\GhostBackup\\Restore",
    });
    render(<VersionHistory />);
    await screen.findByText("2026-01-02 08:00:00");
    fireEvent.click(screen.getByLabelText("Dry-run mode"));
    fireEvent.click(screen.getByRole("button", { name: "Restore this version" }));
    await waitFor(() =>
      expect(apiMocks.restore).toHaveBeenCalledWith(
        expect.objectContaining({ run_id: 2, dry_run: false })
      )
    );
    expect(await screen.findByText(/Restore complete/)).toBeTruthy();
  });

  it("shows an error when restoring fails", async () => {
    apiMocks.restore.mockRejectedValue(new Error("Backup file not found on SSD"));
    render(<VersionHistory />);
    await screen.findByText("2026-01-02 08:00:00");
    fireEvent.click(screen.getByRole("button", { name: "Preview restore" }));
    expect(await screen.findByText(/Backup file not found on SSD/)).toBeTruthy();
  });
});
