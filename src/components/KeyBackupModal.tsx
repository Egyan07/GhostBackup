import { useState } from "react";
import Icon from "./Icon";

export interface EncryptionKeyInfo {
  key: string | null;
  envFile: string;
  packaged: boolean;
}

export default function KeyBackupModal({
  info,
  onConfirm,
}: {
  info: EncryptionKeyInfo;
  onConfirm: () => void;
}) {
  const [copied, setCopied] = useState(false);

  const copy = () => {
    if (!info.key) return;
    navigator.clipboard
      .writeText(info.key)
      .then(() => {
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      })
      .catch(() => {});
  };

  return (
    <div
      className="modal-overlay"
      role="dialog"
      aria-modal="true"
      aria-labelledby="key-backup-title"
    >
      <div className="modal-box">
        <div id="key-backup-title" className="modal-title modal-title-danger">
          <Icon name="alert" size={16} />
          Save your encryption key
        </div>
        <p className="text-sm text-secondary" style={{ lineHeight: 1.6, marginBottom: 16 }}>
          This key encrypts your GhostBackup backups. Copy it now and store it on a separate device,
          such as a password manager or USB drive.
        </p>
        <ul className="modal-list">
          <li>
            If you lose this key, you <strong>cannot restore your backups</strong>.
          </li>
          <li>Do not keep the only copy on this PC.</li>
          {info.envFile && (
            <li>
              A copy is saved on this PC at{" "}
              <code className="inline-code" style={{ wordBreak: "break-all" }}>
                {info.envFile}
              </code>
            </li>
          )}
        </ul>
        {info.key && <div className="key-display">{info.key}</div>}
        <div className="flex gap-8 mb-16">
          <button className="btn btn-secondary btn-sm" onClick={copy}>
            {copied ? "Copied" : "Copy Key"}
          </button>
        </div>
        <div className="flex gap-10">
          <button className="btn btn-primary" onClick={onConfirm}>
            I have saved the key
          </button>
        </div>
      </div>
    </div>
  );
}
