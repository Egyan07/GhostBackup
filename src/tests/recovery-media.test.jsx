import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";

const apiMocks = vi.hoisted(() => ({
  recoveryMediaStatus: vi.fn(),
  startRecoveryMedia: vi.fn(),
}));

vi.mock("../api-client", () => ({
  default: {
    recoveryMediaStatus: apiMocks.recoveryMediaStatus,
    startRecoveryMedia: apiMocks.startRecoveryMedia,
  },
}));

import RecoveryMedia from "../pages/RecoveryMedia";

const GIB = 1024 ** 3;

const STATUS = {
  adk: {
    available: true,
    platform_supported: true,
    root: "C:\\Program Files (x86)\\Windows Kits\\10\\Assessment and Deployment Kit",
    copype: "C:\\ADK\\copype.cmd",
    make_winpe_media: "C:\\ADK\\MakeWinPEMedia.cmd",
    dism: "C:\\ADK\\dism.exe",
    tool_available: true,
    tool_path: "C:\\tool.exe",
    tool_error: "",
    install_url: "https://learn.microsoft.com/winpe",
    message: "Windows ADK and the WinPE add-on are ready.",
    default_iso_path:
      "C:\\Users\\test\\Documents\\GhostBackup\\RecoveryMedia\\GhostBackupRecovery.iso",
    min_usb_bytes: 512 * 1024 * 1024,
  },
  tool_available: true,
  tool_error: "",
  drives: [
    {
      disk: 1,
      drive_letter: "E",
      model: "USB Stick",
      size: 8 * GIB,
      partition_size: 8 * GIB,
      label: "USB",
      bus_type: "USB",
      is_system: false,
      is_boot: false,
    },
  ],
  drive_error: "",
  state: {
    running: false,
    mode: null,
    drive_letter: null,
    iso_path: null,
    phase: null,
    started_at: null,
    finished_at: null,
    last_result: null,
    last_error: null,
    log_path: null,
  },
  log_tail: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.recoveryMediaStatus.mockResolvedValue(STATUS);
  apiMocks.startRecoveryMedia.mockResolvedValue({
    message: "Recovery media build started",
    running: true,
  });
});

describe("RecoveryMedia page", () => {
  it("shows ADK ready and build options", async () => {
    render(<RecoveryMedia />);
    expect(await screen.findByText("Windows ADK and the WinPE add-on are ready.")).toBeTruthy();
    expect(screen.getByLabelText("Output").value).toBe("both");
    expect(screen.getByLabelText("ISO file path").value).toContain("GhostBackupRecovery.iso");
    expect(screen.getByText(/Drive E: USB Stick/)).toBeTruthy();
  });

  it("guides ADK install when ADK is missing", async () => {
    apiMocks.recoveryMediaStatus.mockResolvedValue({
      ...STATUS,
      adk: {
        ...STATUS.adk,
        available: false,
        message: "Windows ADK and the WinPE add-on were not found.",
      },
      tool_available: false,
      tool_error: "Recovery tool is not built.",
    });
    render(<RecoveryMedia />);
    expect(await screen.findByText(/were not found/)).toBeTruthy();
    const link = screen.getByRole("link", { name: /Microsoft WinPE setup guide/ });
    expect(link.getAttribute("href")).toContain("learn.microsoft.com");
    expect(screen.getByText("Recovery tool is not built.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Build recovery media" }).disabled).toBe(true);
  });

  it("requires the typed USB drive letter before building", async () => {
    render(<RecoveryMedia />);
    await screen.findByText("Windows ADK and the WinPE add-on are ready.");
    const button = screen.getByRole("button", { name: "Build recovery media" });
    expect(button.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Type the USB drive letter to confirm"), {
      target: { value: "e" },
    });
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    await waitFor(() =>
      expect(apiMocks.startRecoveryMedia).toHaveBeenCalledWith({
        mode: "both",
        drive_letter: "E",
        confirm_letter: "E",
        iso_path: "C:\\Users\\test\\Documents\\GhostBackup\\RecoveryMedia\\GhostBackupRecovery.iso",
      })
    );
    expect(await screen.findByText(/Approve the Windows administrator prompt/)).toBeTruthy();
  });

  it("builds ISO only without a USB confirmation", async () => {
    render(<RecoveryMedia />);
    await screen.findByText("Windows ADK and the WinPE add-on are ready.");
    fireEvent.change(screen.getByLabelText("Output"), { target: { value: "iso" } });
    expect(screen.queryByLabelText("Type the USB drive letter to confirm")).toBeNull();
    const button = screen.getByRole("button", { name: "Build recovery media" });
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    await waitFor(() =>
      expect(apiMocks.startRecoveryMedia).toHaveBeenCalledWith({
        mode: "iso",
        drive_letter: null,
        confirm_letter: null,
        iso_path: STATUS.adk.default_iso_path,
      })
    );
  });

  it("shows build progress and completed result", async () => {
    apiMocks.recoveryMediaStatus.mockResolvedValueOnce({
      ...STATUS,
      state: {
        ...STATUS.state,
        running: true,
        phase: "building",
        mode: "both",
        drive_letter: "E",
      },
      log_tail: ["[phase] start", "[phase] copying WinPE files"],
    });
    render(<RecoveryMedia />);
    expect(await screen.findByText("Building recovery media…")).toBeTruthy();
    expect(screen.getByText(/copying WinPE files/)).toBeTruthy();

    apiMocks.recoveryMediaStatus.mockResolvedValue({
      ...STATUS,
      state: {
        ...STATUS.state,
        running: false,
        phase: "done",
        last_result: {
          mode: "both",
          drive_letter: "E",
          iso_path: "D:\\Out\\media.iso",
          work_dir: "C:\\Temp\\work",
          log_path: "C:\\Temp\\work\\build.log",
          log_tail: ["[phase] done"],
        },
      },
    });
    render(<RecoveryMedia />);
    expect(await screen.findByText(/Recovery media ready/)).toBeTruthy();
    expect(screen.getByText(/D:\\Out\\media.iso/)).toBeTruthy();
    expect(screen.getByText(/USB: E:/)).toBeTruthy();
  });

  it("shows a build error", async () => {
    apiMocks.recoveryMediaStatus.mockResolvedValue({
      ...STATUS,
      state: {
        ...STATUS.state,
        running: false,
        phase: "failed",
        last_error: "Recovery media build failed: DISM mount failed",
      },
      log_tail: ["ERROR: DISM mount failed"],
    });
    render(<RecoveryMedia />);
    expect((await screen.findAllByText(/DISM mount failed/)).length).toBeGreaterThan(0);
  });

  it("starts with no USB drives and warns", async () => {
    apiMocks.recoveryMediaStatus.mockResolvedValue({ ...STATUS, drives: [] });
    render(<RecoveryMedia />);
    await screen.findByText("Windows ADK and the WinPE add-on are ready.");
    expect(screen.getByText("No USB drive found")).toBeTruthy();
    expect(screen.getByText(/Plug in a USB drive/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Build recovery media" }).disabled).toBe(true);
  });
});
