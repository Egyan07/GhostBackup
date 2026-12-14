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
  | "chevronDown"
  | "arrowRight";

interface IconProps {
  name: IconName;
  size?: number;
  className?: string;
  strokeWidth?: number;
}

/** Authored 24-grid line icons, drawn for this interface. One stroke weight throughout. */
const PATHS: Record<IconName, JSX.Element> = {
  dashboard: (
    <>
      <path d="M4 4h6.5v7.5H4zM13.5 4H20v4.5h-6.5zM13.5 11H20v9h-6.5zM4 14.5h6.5V20H4z" />
    </>
  ),
  play: <path d="M8 4.8 19 12 8 19.2z" />,
  logs: (
    <>
      <path d="M4 6h16M4 12h16M4 18h10" />
    </>
  ),
  config: (
    <>
      <path d="M5 4v6M5 14v6M12 4v3M12 11v9M19 4v9M19 17v3" />
      <path d="M2.5 12h5M9.5 9h5M16.5 15h5" />
    </>
  ),
  restore: (
    <>
      <path d="M4 9h9a5.5 5.5 0 0 1 0 11H8" />
      <path d="M8 5 4 9l4 4" />
    </>
  ),
  settings: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 3.5v2M12 18.5v2M4.8 7.8l1.7 1.7M17.5 14.5l1.7 1.7M3.5 12h2M18.5 12h2M4.8 16.2l1.7-1.7M17.5 9.5l1.7-1.7" />
    </>
  ),
  bell: (
    <>
      <path d="M6.5 10a5.5 5.5 0 0 1 11 0c0 3.2.7 4.9 1.5 6H5c.8-1.1 1.5-2.8 1.5-6Z" />
      <path d="M10 19a2 2 0 0 0 4 0" />
    </>
  ),
  sun: (
    <>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2.5v2M12 19.5v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M2.5 12h2M19.5 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4" />
    </>
  ),
  moon: <path d="M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5Z" />,
  alert: (
    <>
      <path d="M12 4 21 19.5H3z" />
      <path d="M12 10v4.5M12 16.8v.4" />
    </>
  ),
  check: <path d="m4.5 12.5 5 5L19.5 7" />,
  close: <path d="M6 6l12 12M18 6 6 18" />,
  refresh: (
    <>
      <path d="M20 12a8 8 0 1 1-2.6-5.9" />
      <path d="M20 4v5h-5" />
    </>
  ),
  folder: (
    <>
      <path d="M3.5 6.5h6l2 2.5h9v9.5h-17z" />
      <path d="M3.5 6.5V19" />
    </>
  ),
  drive: (
    <>
      <rect x="3.5" y="5" width="17" height="14" rx="1.5" />
      <path d="M3.5 14h17" />
      <path d="M7 16.8h.4M11 16.8h.4" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="6" />
      <path d="m15.5 15.5 4 4" />
    </>
  ),
  download: (
    <>
      <path d="M12 4v11M7.5 10.5 12 15l4.5-4.5" />
      <path d="M4.5 19.5h15" />
    </>
  ),
  plus: <path d="M12 5v14M5 12h14" />,
  trash: (
    <>
      <path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13" />
    </>
  ),
  clock: (
    <>
      <circle cx="12" cy="12" r="8" />
      <path d="M12 7.5V12l3 2" />
    </>
  ),
  shield: (
    <>
      <path d="M12 3.5 19.5 6v5.5c0 4.2-3 7.2-7.5 9-4.5-1.8-7.5-4.8-7.5-9V6z" />
      <path d="m8.8 11.8 2.2 2.2 4.2-4.4" />
    </>
  ),
  chevronDown: <path d="m6 9.5 6 6 6-6" />,
  arrowRight: <path d="M4 12h15M14 7l5 5-5 5" />,
};

export default function Icon({ name, size = 16, className, strokeWidth = 1.6 }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="square"
      strokeLinejoin="miter"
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
