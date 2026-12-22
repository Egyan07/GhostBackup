import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "@testing-library/react";

const apiMocks = vi.hoisted(() => ({
  imagesStatus: vi.fn(),
  startImage: vi.fn(),
  verifyImage: vi.fn(),
  restoreImage: vi.fn(),
}));

vi.mock("../api-client", () => ({
  default: {
    imagesStatus: apiMocks.imagesStatus,
    startImage: apiMocks.startImage,
    verifyImage: apiMocks.verifyImage,
    restoreImage: apiMocks.restoreImage,
  },
}));

import Images from "../pages/Images";

const GIB = 1024 ** 3;

const STATUS = {
  images: [
    {
      id: 1,
      created_at: "2026-12-20T03:00:00",
      status: "success",
      disk_model: "Samsung SSD",
      disk_serial: "S1",
      disk_size: 512 * GIB,
      sector_size: 512,
      chunks_count: 120,
      data_bytes: 5 * GIB,
      stored_bytes: 4 * GIB,
      verified_at: null,
      duration_seconds: 300,
    },
    {
      id: 2,
      created_at: "2026-12-19T03:00:00",
      status: "failed",
      disk_model: "Old disk",
      disk_size: 100 * GIB,
      chunks_count: 0,
      data_bytes: 0,
      stored_bytes: 0,
      error: "VSS failed",
    },
  ],
  disks: [
    {
      disk: 0,
      model: "System NVMe",
      serial: "SYS1",
      size: 512 * GIB,
      sector_size: 512,
      is_system: true,
      partition_style: "GPT",
      partitions: [],
    },
    {
      disk: 1,
      model: "Spare HDD",
      serial: "HDD1",
      size: 1000 * GIB,
      sector_size: 512,
      is_system: false,
      partition_style: "MBR",
      partitions: [],
    },
  ],
  helper_available: true,
  engine_available: true,
  paused: false,
  state: {
    running: false,
    image_id: null,
    phase: null,
    bytes_done: 0,
    bytes_total: 0,
    last_result: null,
    last_error: null,
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.imagesStatus.mockResolvedValue(STATUS);
  apiMocks.startImage.mockResolvedValue({ message: "started", running: true });
  apiMocks.verifyImage.mockResolvedValue({
    image_id: 1,
    verified: true,
    chunks: 120,
    data_bytes: 5 * GIB,
    data_human: "5.0 GB",
  });
  apiMocks.restoreImage.mockResolvedValue({
    image_id: 1,
    restored_bytes: 5 * GIB,
    restored_human: "5.0 GB",
    target_size: 1000 * GIB,
  });
});

describe("Images page", () => {
  it("shows source disks, saved images, and failed image error", async () => {
    render(<Images />);
    expect(await screen.findByText("Full disk images")).toBeTruthy();
    expect(screen.getByText(/Disk 0: System NVMe/)).toBeTruthy();
    expect(screen.getByText("Image #1")).toBeTruthy();
    expect(screen.getByText("VSS failed")).toBeTruthy();
    expect(screen.getByText(/120 chunks/)).toBeTruthy();
  });

  it("creates an image for the selected disk", async () => {
    render(<Images />);
    await screen.findByText("Full disk images");
    fireEvent.click(screen.getByText("Create full image"));
    await waitFor(() => expect(apiMocks.startImage).toHaveBeenCalledWith({ source_disk: 0 }));
  });

  it("verifies an image", async () => {
    render(<Images />);
    await screen.findByText("Full disk images");
    fireEvent.click(screen.getByText("Verify"));
    await waitFor(() => expect(apiMocks.verifyImage).toHaveBeenCalledWith(1));
    expect(await screen.findByText(/verified: 120 chunks/)).toBeTruthy();
  });

  it("blocks image creation when paused or helper is missing", async () => {
    apiMocks.imagesStatus.mockResolvedValue({
      ...STATUS,
      paused: true,
      helper_available: false,
    });
    render(<Images />);
    expect(await screen.findByText(/Backups are paused/)).toBeTruthy();
    expect(screen.getByText(/Imaging helper is not built/)).toBeTruthy();
    expect(screen.getByText("Create full image").disabled).toBe(true);
  });

  it("restores to a non-system disk only after typed confirmation", async () => {
    render(<Images />);
    await screen.findByText("Full disk images");
    fireEvent.click(screen.getByText("Restore…"));

    const diskSelect = screen.getByLabelText("Target disk");
    const options = within(diskSelect).getAllByRole("option");
    expect(options.some((o) => o.textContent.includes("System NVMe"))).toBe(false);
    expect(options.some((o) => o.textContent.includes("Spare HDD"))).toBe(true);

    fireEvent.change(diskSelect, { target: { value: "1" } });
    const button = screen.getByText("Restore to disk");
    expect(button.disabled).toBe(true);

    fireEvent.change(screen.getByLabelText("Type the target disk number to confirm"), {
      target: { value: "1" },
    });
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    await waitFor(() =>
      expect(apiMocks.restoreImage).toHaveBeenCalledWith(1, {
        mode: "disk",
        disk: 1,
        confirm_disk: 1,
      })
    );
    expect(await screen.findByText(/Restore complete: 5.0 GB/)).toBeTruthy();
  });

  it("restores to a VHDX file path", async () => {
    render(<Images />);
    await screen.findByText("Full disk images");
    fireEvent.click(screen.getByText("Restore…"));
    fireEvent.change(screen.getByLabelText("Restore target"), { target: { value: "vhdx" } });

    const pathInput = screen.getByLabelText("VHDX file path");
    const button = screen.getByText("Restore to VHDX");
    expect(button.disabled).toBe(true);
    fireEvent.change(pathInput, { target: { value: "D:\\Restore\\full.vhdx" } });
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    await waitFor(() =>
      expect(apiMocks.restoreImage).toHaveBeenCalledWith(1, {
        mode: "vhdx",
        path: "D:\\Restore\\full.vhdx",
      })
    );
    expect(await screen.findByText(/VHDX restore complete/)).toBeTruthy();
  });

  it("shows an error when restore fails", async () => {
    apiMocks.restoreImage.mockRejectedValue(new Error("Typed disk number does not match"));
    render(<Images />);
    await screen.findByText("Full disk images");
    fireEvent.click(screen.getByText("Restore…"));
    fireEvent.change(screen.getByLabelText("Target disk"), { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("Type the target disk number to confirm"), {
      target: { value: "1" },
    });
    fireEvent.click(screen.getByText("Restore to disk"));
    expect(await screen.findByText("Typed disk number does not match")).toBeTruthy();
  });
});
