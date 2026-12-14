import Icon from "./Icon";

interface ErrBannerError {
  message?: string;
  code?: string | null;
  fix?: string | null;
}

interface ErrBannerProps {
  error?: ErrBannerError | string | null;
  onDismiss?: () => void;
}

export default function ErrBanner({ error, onDismiss }: ErrBannerProps) {
  if (!error) return null;

  const message = typeof error === "string" ? error : error?.message || String(error);
  const code = typeof error === "string" ? null : (error?.code ?? null);
  const fix = typeof error === "string" ? null : (error?.fix ?? null);

  if (!message) return null;

  return (
    <div className="alert alert-error mb-12 flex justify-between items-center" role="alert">
      <div className="flex items-center gap-8 min-w-0">
        <span className="alert-icon" aria-label="Warning" role="img">
          <Icon name="alert" size={15} />
        </span>
        <div className="min-w-0">
          <div className="flex items-center gap-8">
            {code && (
              <span className="err-code" style={{ fontFamily: "var(--font-mono)" }}>
                {code}
              </span>
            )}
            <span>{message}</span>
          </div>
          {fix && <div className="err-fix">Fix: {fix}</div>}
        </div>
      </div>
      {onDismiss && (
        <button
          onClick={onDismiss}
          className="btn btn-ghost btn-sm"
          aria-label="Dismiss error"
          style={{ marginLeft: 8, flexShrink: 0 }}
        >
          <Icon name="close" size={13} />
        </button>
      )}
    </div>
  );
}
