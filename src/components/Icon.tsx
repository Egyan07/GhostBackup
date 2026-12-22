import type { JSX } from "react";

export type IconName =
  | "dashboard"
  | "play"
  | "logs"
  | "config"
  | "restore"
  | "settings"
  | "bell"
  | "sun"
  | "moon"
  | "alert"
  | "check"
  | "close"
  | "refresh"
  | "folder"
  | "drive"
  | "search"
  | "download"
  | "plus"
  | "trash"
  | "clock"
  | "shield"
  | "history"
  | "chevronDown"
  | "arrowRight";

interface IconProps {
  name: IconName;
  size?: number;
  className?: string;
  strokeWidth?: number;
}

/**
 * App line icons. One 24 grid, one fine stroke weight, rounded joins.
 * Drawn as a family so every screen keeps the same visual voice as the brand.
 */
const PATHS: Record<IconName, JSX.Element> = {
  dashboard: (
    <>
      <rect x="3.75" y="3.75" width="6.5" height="7.5" rx="1.6" />
      <rect x="13.75" y="3.75" width="6.5" height="4.5" rx="1.6" />
      <rect x="13.75" y="11.25" width="6.5" height="9" rx="1.6" />
      <rect x="3.75" y="14.5" width="6.5" height="5.75" rx="1.6" />
    </>
  ),
  play: (
    <path d="M8.2 5.1c0-.8.85-1.3 1.5-.92l10.1 6.15a1.1 1.1 0 0 1 0 1.88L9.7 18.36a1.05 1.05 0 0 1-1.5-.92V5.1Z" />
  ),
  logs: (
    <>
      <path d="M8.2 6.5h11.3M8.2 12h11.3M8.2 17.5h7.6" />
      <circle cx="4.2" cy="6.5" r="0.85" fill="currentColor" stroke="none" />
      <circle cx="4.2" cy="12" r="0.85" fill="currentColor" stroke="none" />
      <circle cx="4.2" cy="17.5" r="0.85" fill="currentColor" stroke="none" />
    </>
  ),
  config: (
    <>
      <path d="M4 6.6h5.8M14.2 6.6H20M4 12h9.8M18.2 12H20M4 17.4h3.8M12.2 17.4H20" />
      <circle cx="12" cy="6.6" r="2.1" />
      <circle cx="16" cy="12" r="2.1" />
      <circle cx="10" cy="17.4" r="2.1" />
    </>
  ),
  restore: (
    <>
      <path d="M4.2 9.1h10.2a5.7 5.7 0 1 1-2.1 11H8.2" />
      <path d="M8 5.2 4 9.1l4 4" />
    </>
  ),
  settings: (
    <>
      <path d="m12 3.4 1.55 1.15 1.9-.32.86 1.72 1.73.88-.33 1.9L18.85 12l-1.14 1.55.33 1.9-1.73.88-.86 1.72-1.9-.32L12 20.6l-1.55-1.15-1.9.32-.86-1.72-1.73-.88.33-1.9L5.15 12l1.14-1.55-.33-1.9 1.73-.88.86-1.72 1.9.32L12 3.4Z" />
      <circle cx="12" cy="12" r="2.8" />
    </>
  ),
  bell: (
    <>
      <path d="M6.3 10.2a5.7 5.7 0 0 1 11.4 0c0 3.3.7 5 1.65 6.25H4.65c.95-1.25 1.65-2.95 1.65-6.25Z" />
      <path d="M9.9 19.35a2.3 2.3 0 0 0 4.2 0" />
      <path d="M12 6.7v2" />
    </>
  ),
  sun: (
    <>
      <circle cx="12" cy="12" r="3.8" />
      <path d="M12 2.8v1.7M12 19.5v1.7M4.6 4.6 5.8 5.8M18.2 18.2l1.2 1.2M2.8 12h1.7M19.5 12h1.7M4.6 19.4l1.2-1.2M18.2 5.8l1.2-1.2" />
    </>
  ),
  moon: <path d="M20 14.4A8.4 8.4 0 0 1 9.6 4a8.4 8.4 0 1 0 10.4 10.4Z" />,
  alert: (
    <>
      <path d="M10.6 4.85 3.2 17.35a1.4 1.4 0 0 0 1.22 2.1h15.16a1.4 1.4 0 0 0 1.22-2.1L13.4 4.85a1.6 1.6 0 0 0-2.8 0Z" />
      <path d="M12 9.4v4.1" />
      <circle cx="12" cy="16.55" r="0.65" fill="currentColor" stroke="none" />
    </>
  ),
  check: <path d="m4.8 12.4 4.7 4.7 9.7-10.2" />,
  close: <path d="M6.2 6.2 17.8 17.8M17.8 6.2 6.2 17.8" />,
  refresh: (
    <>
      <path d="M19.7 12a7.7 7.7 0 0 1-13.2 5.3" />
      <path d="M4.3 12a7.7 7.7 0 0 1 13.2-5.3" />
      <path d="M17.5 3.4v3.4h-3.4M6.5 20.6v-3.4h3.4" />
    </>
  ),
  folder: (
    <>
      <path d="M3.6 6.6a1.6 1.6 0 0 1 1.6-1.6h4.1l1.9 2.4h7.6a1.6 1.6 0 0 1 1.6 1.6v8a1.6 1.6 0 0 1-1.6 1.6H5.2a1.6 1.6 0 0 1-1.6-1.6V6.6Z" />
      <path d="M3.8 9.7h16.4" />
    </>
  ),
  drive: (
    <>
      <rect x="3.4" y="5.2" width="17.2" height="13.6" rx="2.2" />
      <path d="M3.4 14.2h17.2" />
      <circle cx="7.2" cy="16.8" r="0.7" fill="currentColor" stroke="none" />
      <path d="M15.8 16.8h1.8" />
    </>
  ),
  search: (
    <>
      <circle cx="10.8" cy="10.8" r="6.1" />
      <path d="m15.4 15.4 4.2 4.2" />
    </>
  ),
  download: (
    <>
      <path d="M12 4v10.8M7.7 10.6 12 14.9l4.3-4.3" />
      <path d="M4.6 19.4h14.8" />
    </>
  ),
  plus: <path d="M12 5.2v13.6M5.2 12h13.6" />,
  trash: (
    <>
      <path d="M4.6 7h14.8M9.6 7V4.7h4.8V7M6.6 7l.95 12.4a1.2 1.2 0 0 0 1.2 1.1h6.5a1.2 1.2 0 0 0 1.2-1.1L17.4 7" />
      <path d="M10.2 10.8v5.8M13.8 10.8v5.8" />
    </>
  ),
  clock: (
    <>
      <circle cx="12" cy="12" r="8.1" />
      <path d="M12 7.6V12l2.9 1.9" />
    </>
  ),
  shield: (
    <>
      <path d="M12 3.5 19.4 6v5.5c0 4.2-3 7.2-7.4 9-4.4-1.8-7.4-4.8-7.4-9V6L12 3.5Z" />
      <path d="m8.9 11.7 2.2 2.2 4.1-4.3" />
    </>
  ),
  history: (
    <>
      <path d="M4.2 12a7.8 7.8 0 1 0 2.35-5.55" />
      <path d="M4.1 4.2v4.1h4.1" />
      <path d="M12 8.1v4l2.9 1.9" />
    </>
  ),
  chevronDown: <path d="m6.2 9.6 5.8 5.8 5.8-5.8" />,
  arrowRight: <path d="M4.2 12h15.2M14.2 6.8l5.2 5.2-5.2 5.2" />,
};

export default function Icon({ name, size = 16, className, strokeWidth = 1.35 }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {PATHS[name]}
    </svg>
  );
}

/** Brand mark: a solid ghost with a notched hem, eyes cut out of the body. */
export function LogoMark({ size = 28 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      aria-hidden="true"
      focusable="false"
      className="logo-mark"
    >
      <path
        fill="currentColor"
        fillRule="evenodd"
        d="M6 24.5V14a10 10 0 0 1 20 0v10.5Q23.5 20.4 21 24.5Q18.5 20.4 16 24.5Q13.5 20.4 11 24.5Q8.5 20.4 6 24.5Z M12.4 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z M19.6 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z"
      />
    </svg>
  );
}
