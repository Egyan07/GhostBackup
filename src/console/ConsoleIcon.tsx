import type { JSX } from "react";

export type ConsoleIconName =
  | "overview"
  | "agents"
  | "alerts"
  | "security"
  | "users"
  | "enrollment"
  | "smtp"
  | "audit"
  | "logout"
  | "refresh"
  | "copy"
  | "arrowLeft";

/**
 * Console line icons. Drawn on a 24 grid with one fine stroke weight and
 * rounded joins so the set reads as a single family beside the brand mark.
 */
const PATHS: Record<ConsoleIconName, JSX.Element> = {
  overview: (
    <>
      <rect x="3.5" y="3.5" width="7" height="7" rx="1.5" />
      <rect x="13.5" y="3.5" width="7" height="4.5" rx="1.5" />
      <rect x="13.5" y="10.5" width="7" height="10" rx="1.5" />
      <path d="M7 14v6.5M4 17.2h6" />
    </>
  ),
  agents: (
    <>
      <rect x="3" y="4.5" width="18" height="12" rx="2" />
      <path d="M8 20.5h8M12 16.5v4" />
      <path d="M7.2 11.2h2.2l1.4-2.7 2.3 5 1.4-2.3h2.3" />
    </>
  ),
  alerts: (
    <>
      <path d="M6.2 10.2a5.8 5.8 0 0 1 11.6 0c0 3.3.7 5 1.7 6.3H4.5c1-1.3 1.7-3 1.7-6.3Z" />
      <path d="M9.8 19.5a2.4 2.4 0 0 0 4.4 0" />
      <path d="M12 6.7v2.1" />
    </>
  ),
  security: (
    <>
      <path d="M12 3.5 19 6v5.5c0 4.2-2.8 7.4-7 9-4.2-1.6-7-4.8-7-9V6z" />
      <path d="m9 12 2.2 2.2L15 10.5" />
    </>
  ),
  users: (
    <>
      <circle cx="9" cy="8.2" r="3" />
      <path d="M3.5 19.5c.4-3.1 2.5-5 5.5-5s5.1 1.9 5.5 5" />
      <path d="M15.5 6.2a2.6 2.6 0 0 1 0 5" />
      <path d="M17 14.8c1.9.6 3.1 2.2 3.5 4.7" />
    </>
  ),
  enrollment: (
    <>
      <circle cx="8" cy="12" r="4.2" />
      <path d="M12.2 12H21M17.6 12v3.2M20.4 12v2.1" />
      <circle cx="8" cy="12" r="1.1" />
    </>
  ),
  smtp: (
    <>
      <rect x="3" y="5.5" width="18" height="13" rx="2" />
      <path d="m3.8 7.3 8.2 6 8.2-6" />
      <path d="M7.8 15.7h8.4" />
    </>
  ),
  audit: (
    <>
      <path d="M5.5 4.5h9.2l3.8 3.8v11.2H5.5z" />
      <path d="M14.5 4.5v4h4" />
      <path d="M8.3 12h4.4M8.3 15.2h6.2M8.3 8.8h2.4" />
    </>
  ),
  logout: (
    <>
      <path d="M10 4.5H5.5v15H10" />
      <path d="M14.5 8.2 18.3 12l-3.8 3.8" />
      <path d="M9.5 12h8.8" />
    </>
  ),
  refresh: (
    <>
      <path d="M19.5 12a7.5 7.5 0 0 1-12.8 5.3" />
      <path d="M4.5 12a7.5 7.5 0 0 1 12.8-5.3" />
      <path d="M17.3 3.2v3.5h-3.5M6.7 20.8v-3.5h3.5" />
    </>
  ),
  copy: (
    <>
      <rect x="8" y="8" width="11.5" height="12" rx="2" />
      <path d="M16 5.5a2 2 0 0 0-2-2H6.5a2 2 0 0 0-2 2V15" />
    </>
  ),
  arrowLeft: (
    <>
      <path d="M19 12H5M10.5 6.5 5 12l5.5 5.5" />
    </>
  ),
};

export default function ConsoleIcon({
  name,
  size = 18,
  className,
}: {
  name: ConsoleIconName;
  size?: number;
  className?: string;
}) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.3}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {PATHS[name]}
    </svg>
  );
}
