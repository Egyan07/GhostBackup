import { useEffect, useState } from "react";
import api from "../api-client";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type { RecoveryMediaStatus } from "../types";

type BuildMode = "iso" | "usb" | "both";

function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = n;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(index === 0 || value >= 10 ? 0 : 1)} ${units[index]}`;
}

export default function RecoveryMedia() {
  const [status, setStatus] = useState<RecoveryMediaStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | string | null>(null);
  const [mode, setMode] = useState<BuildMode>("both");
  const [drive, setDrive] = useState("");
  const [confirm, setConfirm] = useState("");
  const [isoPath, setIsoPath] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = () =>
    api
      .recoveryMediaStatus()
      .then((next) => {
        setStatus(next);
        setIsoPath((current) => current || next.adk?.default_iso_path || "");
        setDrive((current) => {
          if (current && (next.drives || []).some((d) => d.drive_letter === current)) {
            return current;
          }
          return next.drives?.[0]?.drive_letter || "";
        });
        return next;
      })
      .catch((e) => {
        setError(e as Error);
        return null;
      });

  useEffect(() => {
    refresh().finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    if (!status?.state.running) return;
    const id = setInterval(() => {
      api
        .recoveryMediaStatus()
        .then(setStatus)
        .catch(() => undefined);
    }, 2000);
    return () => clearInterval(id);
  }, [status?.state.running]);

  const startBuild = async () => {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      await api.startRecoveryMedia({
        mode,
        drive_letter: requiresUsb ? drive : null,
        confirm_letter: requiresUsb ? confirm.trim().toUpperCase() : null,
        iso_path: requiresIso ? isoPath.trim() : null,
      });
      setMessage("Build started. Approve the Windows administrator prompt if it appears.");
      await refresh();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(false);
    }
  };

  if (loading) return <LoadingState />;
  if (!status) {
    return <ErrBanner error={error} onDismiss={() => setError(null)} />;
  }

  const requiresIso = mode !== "usb";
  const requiresUsb = mode !== "iso";
  const running = Boolean(status.state.running);
  const drives = status.drives || [];
  const adkReady = Boolean(
    status.adk.available && status.tool_available && status.adk.platform_supported
  );
  const confirmMatches = drive !== "" && confirm.trim().toUpperCase() === drive;
  const canBuild =
    adkReady &&
    !busy &&
    !running &&
    (!requiresUsb || confirmMatches) &&
    (!requiresIso || isoPath.trim().length > 0);
  const result = status.state.last_result;

  return (
    <div>
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      <div className="card mb-16">
        <div className="card-head">
          <div className="card-title">Recovery media</div>
          <span className="text-xs text-tertiary">Bootable restore</span>
        </div>
        <div className="text-sm text-secondary measure" style={{ marginTop: 12 }}>
          Builds a Windows PE recovery ISO and USB drive. The media includes GhostBackup Recovery.
          Boot the target PC from it, plug in the backup drive, choose the image, type the
          encryption key, and restore the image to a physical disk.
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-head mb-12">
          <div className="card-title">Windows ADK</div>
          <button
            className="btn btn-secondary btn-sm"
            onClick={() => {
              setError(null);
              refresh();
            }}
            disabled={running}
          >
            Check again
          </button>
        </div>

        {!status.adk.platform_supported ? (
          <div className="alert alert-warn">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>{status.adk.message}</span>
          </div>
        ) : status.adk.available ? (
          <div>
            <div className="text-sm text-green">Windows ADK and the WinPE add-on are ready.</div>
            <div className="text-xs text-tertiary mono mt-8">{status.adk.root}</div>
          </div>
        ) : (
          <>
            <div className="alert alert-warn mb-12">
              <span className="alert-icon" aria-label="Warning" role="img">
                <Icon name="alert" size={15} />
              </span>
              <span>{status.adk.message}</span>
            </div>
            <div className="text-sm text-secondary measure mb-12">
              Install Microsoft Windows ADK and the Windows PE add-on, then restart GhostBackup or
              click Check again.{" "}
              <a
                href={status.adk.install_url}
                target="_blank"
                rel="noreferrer"
                style={{ color: "var(--accent)" }}
              >
                Open the Microsoft WinPE setup guide
              </a>
            </div>
            <ol className="text-sm text-secondary" style={{ paddingLeft: 20, lineHeight: 1.7 }}>
              <li>Install the Windows ADK for Windows 11.</li>
              <li>Select the Windows PE add-on during setup.</li>
              <li>Click Check again.</li>
            </ol>
          </>
        )}

        {!status.tool_available && (
          <div className="alert alert-warn mt-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              {status.tool_error ||
                "Recovery tool is not built. Run the installer again or build recovery-tool."}
            </span>
          </div>
        )}
        {status.drive_error && (
          <div className="alert alert-warn mt-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>{status.drive_error}</span>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-title">Build recovery media</div>
        <div className="text-sm text-secondary measure" style={{ marginTop: 8 }}>
          Windows asks for administrator approval when the build starts. The build can take several
          minutes.
        </div>

        <div className="fg" style={{ marginTop: 12 }}>
          <label className="input-label" htmlFor="media-mode">
            Output
          </label>
          <select
            id="media-mode"
            className="fi"
            value={mode}
            onChange={(e) =>
              setMode(e.target.value === "iso" ? "iso" : e.target.value === "usb" ? "usb" : "both")
            }
            disabled={running}
          >
            <option value="both">ISO file and USB drive (recommended)</option>
            <option value="iso">ISO file only</option>
            <option value="usb">USB drive only</option>
          </select>
        </div>

        {requiresIso && (
          <div className="fg">
            <label className="input-label" htmlFor="media-iso-path">
              ISO file path
            </label>
            <input
              id="media-iso-path"
              className="fi mono"
              value={isoPath}
              onChange={(e) => setIsoPath(e.target.value)}
              disabled={running}
              placeholder="C:\\Users\\you\\Documents\\GhostBackup\\RecoveryMedia\\GhostBackupRecovery.iso"
            />
          </div>
        )}

        {requiresUsb && (
          <>
            <div className="fg">
              <label className="input-label" htmlFor="media-usb-drive">
                USB drive
              </label>
              <select
                id="media-usb-drive"
                className="fi"
                value={drive}
                onChange={(e) => setDrive(e.target.value)}
                disabled={running || drives.length === 0}
              >
                {drives.length === 0 && <option value="">No USB drive found</option>}
                {drives.map((item) => (
                  <option key={`${item.disk}-${item.drive_letter}`} value={item.drive_letter}>
                    Drive {item.drive_letter}: {item.model || "USB disk"} ({formatBytes(item.size)})
                    {item.label ? ` · ${item.label}` : ""}
                  </option>
                ))}
              </select>
              {drives.length === 0 && (
                <div className="text-xs text-tertiary mt-4">
                  Plug in a USB drive, then click Check again.
                </div>
              )}
            </div>

            <div className="alert alert-warn mb-12">
              <span className="alert-icon" aria-label="Warning" role="img">
                <Icon name="alert" size={15} />
              </span>
              <span>
                This erases all data on USB drive {drive ? `${drive}:` : "selected in the list"} and
                writes the recovery media to it. Check the drive letter carefully.
              </span>
            </div>

            <div className="fg">
              <label className="input-label" htmlFor="media-confirm-letter">
                Type the USB drive letter to confirm
              </label>
              <input
                id="media-confirm-letter"
                className="fi mono"
                maxLength={2}
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                disabled={running}
                placeholder={drive || "E"}
              />
            </div>
          </>
        )}

        {!running && (
          <button className="btn btn-primary" onClick={startBuild} disabled={!canBuild}>
            {busy ? "Starting…" : "Build recovery media"}
          </button>
        )}

        {running && (
          <div className="mt-12">
            <div className="flex items-center gap-8 text-sm">
              <span className="run-band-pulse" />
              {status.state.phase === "starting"
                ? "Starting recovery media build…"
                : "Building recovery media…"}
            </div>
          </div>
        )}

        {status.log_tail.length > 0 && (running || status.state.last_error) && (
          <pre
            className="mono"
            style={{
              marginTop: 12,
              padding: 10,
              background: "var(--sheet-2)",
              border: "1px solid var(--rule)",
              borderRadius: "var(--r-md)",
              fontSize: 11,
              lineHeight: 1.5,
              whiteSpace: "pre-wrap",
              maxHeight: 180,
              overflow: "auto",
            }}
          >
            {status.log_tail.join("\n")}
          </pre>
        )}

        {status.state.last_error && !running && (
          <div className="alert alert-error mt-12">
            <span className="alert-icon" aria-label="Error" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>{status.state.last_error}</span>
          </div>
        )}

        {result && !running && !status.state.last_error && (
          <div className="text-sm text-green mt-12">
            Recovery media ready.
            {result.iso_path ? ` ISO: ${result.iso_path}` : ""}
            {result.drive_letter ? ` USB: ${result.drive_letter}:` : ""}
          </div>
        )}

        {message && (
          <div className="text-sm mt-8" style={{ color: "var(--green)" }}>
            {message}
          </div>
        )}
      </div>
    </div>
  );
}
