import { useEffect, useState } from "react";
import api from "../api-client";
import ErrBanner from "../components/ErrBanner";
import LoadingState from "../components/LoadingState";
import Icon from "../components/Icon";
import type { ImageRecord, ImagesStatus } from "../types";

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

function formatWhen(value?: string | null): string {
  if (!value) return "";
  return value.slice(0, 19).replace("T", " ");
}

export default function Images() {
  const [status, setStatus] = useState<ImagesStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | string | null>(null);
  const [sourceDisk, setSourceDisk] = useState<number | "">("");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [restoreImage, setRestoreImage] = useState<ImageRecord | null>(null);
  const [mode, setMode] = useState<"disk" | "vhdx">("disk");
  const [targetDisk, setTargetDisk] = useState<number | "">("");
  const [confirmDisk, setConfirmDisk] = useState("");
  const [vhdxPath, setVhdxPath] = useState("");

  const refresh = () =>
    api
      .imagesStatus()
      .then((next) => {
        setStatus(next);
        setSourceDisk((current) => {
          if (current !== "" && (next.disks || []).some((d) => d.disk === current)) return current;
          const system = (next.disks || []).find((d) => d.is_system);
          return system?.disk ?? next.disks?.[0]?.disk ?? "";
        });
        setTargetDisk((current) => {
          if (
            current !== "" &&
            (next.disks || []).some((d) => d.disk === current && !d.is_system)
          ) {
            return current;
          }
          const first = (next.disks || []).find((d) => !d.is_system);
          return first?.disk ?? "";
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
        .imagesStatus()
        .then(setStatus)
        .catch(() => undefined);
    }, 2000);
    return () => clearInterval(id);
  }, [status?.state.running]);

  const createImage = async () => {
    if (sourceDisk === "") return;
    setBusy("create");
    setMessage(null);
    setError(null);
    try {
      await api.startImage({ source_disk: Number(sourceDisk) });
      setMessage("Image job started. Approve the Windows administrator prompt if it appears.");
      await refresh();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(null);
    }
  };

  const verifyImage = async (id: number) => {
    setBusy(`verify-${id}`);
    setMessage(null);
    setError(null);
    try {
      const result = await api.verifyImage(id);
      setMessage(`Image #${id} verified: ${result.chunks} chunks, ${result.data_human}.`);
      await refresh();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(null);
    }
  };

  const restore = async () => {
    if (!restoreImage) return;
    setBusy("restore");
    setMessage(null);
    setError(null);
    try {
      if (mode === "disk") {
        const result = await api.restoreImage(restoreImage.id, {
          mode: "disk",
          disk: Number(targetDisk),
          confirm_disk: Number(confirmDisk),
        });
        setMessage(
          `Restore complete: ${result.restored_human} written to disk ${targetDisk}. You can unplug the disk and boot from it.`
        );
      } else {
        await api.restoreImage(restoreImage.id, { mode: "vhdx", path: vhdxPath.trim() });
        setMessage(`VHDX restore complete: ${vhdxPath.trim()}`);
      }
      setRestoreImage(null);
      await refresh();
    } catch (e) {
      setError(e as Error);
    } finally {
      setBusy(null);
    }
  };

  if (loading) return <LoadingState />;

  const disks = status?.disks || [];
  const images = status?.images || [];
  const running = Boolean(status?.state.running);
  const selectedDisk = disks.find((d) => d.disk === sourceDisk);
  const canRestoreDisk =
    mode === "disk" &&
    targetDisk !== "" &&
    confirmDisk.trim() === String(targetDisk) &&
    busy !== "restore";
  const canRestoreVhdx = mode === "vhdx" && vhdxPath.trim().length > 0 && busy !== "restore";
  const progressPct =
    running && status?.state.bytes_total
      ? Math.min(100, Math.round((status.state.bytes_done / status.state.bytes_total) * 100))
      : 0;

  return (
    <div>
      <ErrBanner error={error} onDismiss={() => setError(null)} />

      <div className="card mb-16">
        <div className="card-head">
          <div className="card-title">Full disk images</div>
          <span className="text-xs text-tertiary">Bare-metal restore</span>
        </div>
        <div className="text-sm text-secondary mb-12 measure" style={{ marginTop: 12 }}>
          Makes a full image of a physical disk every sector, skips empty space, and stores it as
          encrypted chunks with the normal backup store. Mounted volumes are read from a VSS
          snapshot. Windows asks for administrator approval when an image or restore starts.
        </div>

        {status?.paused && (
          <div className="alert alert-warn mb-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              Backups are paused after a possible ransomware attack. Resume backups in Settings
              before you make a new image.
            </span>
          </div>
        )}
        {status && !status.helper_available && (
          <div className="alert alert-warn mb-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>
              Imaging helper is not built. Run the installer again or build the imaging helper.
            </span>
          </div>
        )}
        {status?.disk_error && (
          <div className="alert alert-warn mb-12">
            <span className="alert-icon" aria-label="Warning" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>{status.disk_error}</span>
          </div>
        )}

        <div className="flex gap-10 items-end">
          <div className="fg flex-1" style={{ marginBottom: 0 }}>
            <label className="input-label" htmlFor="image-source-disk">
              Source disk
            </label>
            <select
              id="image-source-disk"
              className="fi"
              value={sourceDisk}
              disabled={running || disks.length === 0}
              onChange={(e) => setSourceDisk(e.target.value === "" ? "" : Number(e.target.value))}
            >
              {disks.length === 0 && <option value="">No disks found</option>}
              {disks.map((disk) => (
                <option key={disk.disk} value={disk.disk}>
                  Disk {disk.disk}: {disk.model || "Unknown disk"} ({formatBytes(disk.size)})
                  {disk.is_system ? " — system disk" : ""}
                </option>
              ))}
            </select>
          </div>
          <button
            className="btn btn-primary"
            onClick={createImage}
            disabled={
              busy === "create" ||
              running ||
              sourceDisk === "" ||
              !status?.engine_available ||
              !status?.helper_available ||
              Boolean(status?.paused)
            }
          >
            {busy === "create" ? "Starting…" : "Create full image"}
          </button>
        </div>
        {selectedDisk && (
          <div className="text-xs text-tertiary mt-8">
            {selectedDisk.model || "Unknown disk"} · serial {selectedDisk.serial || "unknown"} ·{" "}
            {selectedDisk.partition_style || "unknown"} · {selectedDisk.partitions?.length || 0}{" "}
            partitions
          </div>
        )}

        {running && (
          <div className="mt-12">
            <div className="text-sm">
              Imaging disk… {formatBytes(status?.state.bytes_done || 0)} of{" "}
              {formatBytes(status?.state.bytes_total || 0)} ({progressPct}%)
            </div>
            <div
              className="mt-8"
              style={{
                height: 6,
                borderRadius: 3,
                background: "var(--border)",
                overflow: "hidden",
              }}
            >
              <div
                style={{
                  width: `${progressPct}%`,
                  height: "100%",
                  background: "var(--accent)",
                  transition: "width 0.3s",
                }}
              />
            </div>
          </div>
        )}
        {status?.state.last_error && !running && (
          <div className="alert alert-error mt-12">
            <span className="alert-icon" aria-label="Error" role="img">
              <Icon name="alert" size={15} />
            </span>
            <span>{status.state.last_error}</span>
          </div>
        )}
        {message && (
          <div className="text-sm mt-8" style={{ color: "var(--green)" }}>
            {message}
          </div>
        )}
      </div>

      {restoreImage && (
        <div className="card mb-16">
          <div className="card-head mb-12">
            <div className="card-title">Restore image #{restoreImage.id}</div>
            <button className="btn btn-secondary btn-sm" onClick={() => setRestoreImage(null)}>
              Cancel
            </button>
          </div>
          <div className="fg">
            <label className="input-label" htmlFor="image-restore-mode">
              Restore target
            </label>
            <select
              id="image-restore-mode"
              className="fi"
              value={mode}
              onChange={(e) => setMode(e.target.value === "vhdx" ? "vhdx" : "disk")}
            >
              <option value="disk">Physical disk (erases the disk)</option>
              <option value="vhdx">VHDX file</option>
            </select>
          </div>
          {mode === "disk" ? (
            <>
              <div className="alert alert-warn mb-12">
                <span className="alert-icon" aria-label="Warning" role="img">
                  <Icon name="alert" size={15} />
                </span>
                <span>
                  This erases every byte on the selected disk and writes the image to it. The disk
                  that holds the running Windows system is blocked. Check the model and serial
                  carefully.
                </span>
              </div>
              <div className="fg">
                <label className="input-label" htmlFor="restore-target-disk">
                  Target disk
                </label>
                <select
                  id="restore-target-disk"
                  className="fi"
                  value={targetDisk}
                  onChange={(e) =>
                    setTargetDisk(e.target.value === "" ? "" : Number(e.target.value))
                  }
                >
                  <option value="">Choose a disk…</option>
                  {disks
                    .filter((d) => !d.is_system)
                    .map((disk) => (
                      <option key={disk.disk} value={disk.disk}>
                        Disk {disk.disk}: {disk.model || "Unknown disk"} ({formatBytes(disk.size)})
                        {disk.serial ? ` · S/N ${disk.serial}` : ""}
                      </option>
                    ))}
                </select>
                {disks.filter((d) => !d.is_system).length === 0 && (
                  <div className="text-xs text-tertiary mt-4">
                    No non-system disk is connected. Plug in the target disk and refresh.
                  </div>
                )}
              </div>
              <div className="fg">
                <label className="input-label" htmlFor="restore-confirm-disk">
                  Type the target disk number to confirm
                </label>
                <input
                  id="restore-confirm-disk"
                  className="fi mono"
                  type="number"
                  min={0}
                  value={confirmDisk}
                  onChange={(e) => setConfirmDisk(e.target.value)}
                  placeholder={targetDisk === "" ? "Pick a disk first" : String(targetDisk)}
                />
              </div>
              <button className="btn btn-danger" onClick={restore} disabled={!canRestoreDisk}>
                {busy === "restore" ? "Restoring…" : "Restore to disk"}
              </button>
            </>
          ) : (
            <>
              <div className="text-sm text-secondary mb-12 measure">
                Writes a fixed VHDX file on this PC. You can open it in Hyper-V, mount it, or boot a
                VM from it. The file must not exist yet.
              </div>
              <div className="fg">
                <label className="input-label" htmlFor="restore-vhdx-path">
                  VHDX file path
                </label>
                <input
                  id="restore-vhdx-path"
                  className="fi mono"
                  value={vhdxPath}
                  onChange={(e) => setVhdxPath(e.target.value)}
                  placeholder="D:\\Restore\\full-image.vhdx"
                />
              </div>
              <button className="btn btn-primary" onClick={restore} disabled={!canRestoreVhdx}>
                {busy === "restore" ? "Restoring…" : "Restore to VHDX"}
              </button>
            </>
          )}
        </div>
      )}

      <div className="card">
        <div className="card-title">Saved images</div>
        {images.length === 0 ? (
          <div className="text-sm text-tertiary" style={{ marginTop: 12 }}>
            No full disk images yet.
          </div>
        ) : (
          images.map((image) => (
            <div
              key={image.id}
              style={{ padding: "12px 0", borderBottom: "1px solid var(--border)" }}
            >
              <div className="flex items-center gap-10" style={{ flexWrap: "wrap" }}>
                <div style={{ fontWeight: 600 }}>Image #{image.id}</div>
                <span
                  className={`pill ${
                    image.status === "success"
                      ? "pill-success"
                      : image.status === "failed"
                        ? "pill-failed"
                        : "pill-running"
                  }`}
                >
                  {image.status}
                </span>
                {image.verified_at && (
                  <span className="text-xs text-tertiary">
                    Verified {formatWhen(image.verified_at)}
                  </span>
                )}
                <div style={{ flex: 1 }} />
                {image.status === "success" && (
                  <>
                    <button
                      className="btn btn-secondary btn-sm"
                      onClick={() => verifyImage(image.id)}
                      disabled={busy === `verify-${image.id}`}
                    >
                      {busy === `verify-${image.id}` ? "Verifying…" : "Verify"}
                    </button>
                    <button
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        setRestoreImage(image);
                        setMode("disk");
                        setConfirmDisk("");
                        setVhdxPath("");
                        setMessage(null);
                      }}
                      disabled={running}
                    >
                      Restore…
                    </button>
                  </>
                )}
              </div>
              <div className="text-xs text-secondary mt-8">
                {formatWhen(image.created_at)} · {image.disk_model || "Unknown disk"} ·{" "}
                {image.size_human || formatBytes(image.disk_size)} · {image.chunks_count} chunks ·
                data {image.data_human || formatBytes(image.data_bytes)}
                {image.duration_seconds != null ? ` · ${image.duration_seconds}s` : ""}
              </div>
              {image.status === "failed" && image.error && (
                <div className="text-xs mt-8" style={{ color: "var(--red)" }}>
                  {image.error}
                </div>
              )}
            </div>
          ))
        )}
      </div>
    </div>
  );
}
