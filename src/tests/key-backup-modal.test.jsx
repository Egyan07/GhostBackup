import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import KeyBackupModal from "../components/KeyBackupModal";

describe("KeyBackupModal", () => {
  it("shows the key, file path, and confirms the user saved the key", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const onConfirm = vi.fn();

    render(
      <KeyBackupModal
        info={{
          key: "test-key-123",
          envFile: "C:\\Users\\test\\AppData\\Roaming\\ghostbackup\\.env.local",
          packaged: true,
        }}
        onConfirm={onConfirm}
      />
    );

    expect(screen.getByText("Save your encryption key")).toBeTruthy();
    expect(screen.getByText("test-key-123")).toBeTruthy();
    expect(
      screen.getByText("C:\\Users\\test\\AppData\\Roaming\\ghostbackup\\.env.local")
    ).toBeTruthy();

    fireEvent.click(screen.getByText("Copy Key"));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("test-key-123"));

    fireEvent.click(screen.getByText("I have saved the key"));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });
});
