import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";

const apiMocks = vi.hoisted(() => ({
  drillStatus: vi.fn(),
  runDrill: vi.fn(),
  updateConfig: vi.fn(),
  drillReportHtml: vi.fn(),
}));

vi.mock("../api-client", () => ({ default: apiMocks }));

import RestoreDrills from "../pages/RestoreDrills";

const STATUS = {
  enabled: true,
  interval_days: 30,
  files_count: 3,
  email_report: true,
  running: false,
  state: { running: false, phase: "idle", last_error: null },
  last_completed: "2027-01-01T04:00:00+00:00",
  last_result: {
    id: 2,
    due_date: "2027-01-01T04:00:00+00:00",
    completed_at: "2027-01-01T04:00:00+00:00",
    kind: "auto",
    status: "success",
    files_checked: 3,
    files_failed: 0,
    files_skipped: 0,
    duration_seconds: 4,
    notes: "Automatic restore drill: 3 of 3 files verified, 0 failed, 0 skipped.",
  },
  days_since_last: 1,
  next_due: "2027-01-31T04:00:00+00:00",
  overdue: false,
  history: [
    {
      id: 2,
      due_date: "2027-01-01T04:00:00+00:00",
      completed_at: "2027-01-01T04:00:00+00:00",
      restore_run_id: 8,
      notes: "Automatic restore drill: 3 of 3 files verified, 0 failed, 0 skipped.",
      kind: "auto",
      status: "success",
      files_checked: 3,
      files_failed: 0,
      files_skipped: 0,
      duration_seconds: 4,
      details: { errors: [], sample: [] },
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.drillStatus.mockResolvedValue(STATUS);
  apiMocks.runDrill.mockResolvedValue({ message: "Restore drill started", running: true });
  apiMocks.updateConfig.mockResolvedValue({});
  apiMocks.drillReportHtml.mockResolvedValue("<html>drill report</html>");
});

describe("RestoreDrills", () => {
  it("shows the last drill status and history", async () => {
    render(<RestoreDrills />);
    await waitFor(() => expect(screen.getByText("Restore drills")).toBeTruthy());
    expect(screen.getByText(/3 checked, 0 failed/)).toBeTruthy();
    expect(screen.getByText("Automatic")).toBeTruthy();
    expect(screen.getAllByText("Passed").length).toBeGreaterThan(0);
    expect(screen.getByText("Run restore drill now")).toBeTruthy();
  });

  it("starts a manual drill with the configured sample size", async () => {
    render(<RestoreDrills />);
    await waitFor(() => expect(screen.getByText("Restore drills")).toBeTruthy());
    fireEvent.click(screen.getByText("Run restore drill now"));
    await waitFor(() => expect(apiMocks.runDrill).toHaveBeenCalledWith({ files_count: 3 }));
    expect(screen.getByText("Restore drill started")).toBeTruthy();
  });

  it("saves schedule settings through the config endpoint", async () => {
    render(<RestoreDrills />);
    await waitFor(() => expect(screen.getByText("Restore drills")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Run every (days)"), { target: { value: "14" } });
    fireEvent.click(screen.getByText("Save drill settings"));
    await waitFor(() =>
      expect(apiMocks.updateConfig).toHaveBeenCalledWith({
        drill_enabled: true,
        drill_interval_days: 14,
        drill_files_count: 3,
        drill_email_report: true,
      })
    );
    expect(screen.getByText("Drill settings saved.")).toBeTruthy();
  });

  it("saves the drill report as PDF through the app bridge", async () => {
    const save = vi.fn().mockResolvedValue({ path: "/tmp/drill.pdf" });
    window.ghostbackup = { saveReportPdf: save };
    render(<RestoreDrills />);
    await waitFor(() => expect(screen.getByText("Restore drills")).toBeTruthy());
    fireEvent.click(screen.getByText("PDF report"));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith(
        "<html>drill report</html>",
        expect.stringContaining("GhostBackup Restore Drill Report")
      )
    );
    expect(screen.getByText("Report saved to /tmp/drill.pdf")).toBeTruthy();
  });
});
