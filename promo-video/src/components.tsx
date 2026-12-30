import type { CSSProperties, ReactNode } from "react";
import { Img, staticFile } from "remotion";
import { C, FONT } from "./theme";

const GHOST_PATH =
  "M6 24.5V14a10 10 0 0 1 20 0v10.5Q23.5 20.4 21 24.5Q18.5 20.4 16 24.5Q13.5 20.4 11 24.5Q8.5 20.4 6 24.5Z M12.4 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z M19.6 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z";

export const GhostMark: React.FC<{
  size: number;
  color?: string;
  style?: CSSProperties;
}> = ({ size, color = C.ink, style }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 32 32"
    style={{ display: "block", overflow: "visible", ...style }}
    aria-hidden
  >
    <path d={GHOST_PATH} fill={color} fillRule="evenodd" transform="translate(0 1.5)" />
  </svg>
);

export const Cursor: React.FC<{
  x: number;
  y: number;
  opacity?: number;
  pressed?: boolean;
  size?: number;
}> = ({ x, y, opacity = 1, pressed = false, size = 54 }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 32 36"
    style={{
      position: "absolute",
      left: x,
      top: y,
      opacity,
      scale: pressed ? "0.86" : "1",
      transformOrigin: "6px 4px",
      zIndex: 40,
      filter: "drop-shadow(0 6px 10px rgba(0,0,0,0.28))",
    }}
    aria-hidden
  >
    <path
      d="M4 3 L4 29 L11 22.5 L15.6 32.5 L20.2 30.4 L15.6 20.6 L25 20 Z"
      fill={C.ink}
      stroke={C.paper}
      strokeWidth="2.4"
      strokeLinejoin="round"
    />
  </svg>
);

export const Stamp: React.FC<{
  children: ReactNode;
  color: string;
  progress: number;
  fontSize?: number;
  rotate?: number;
  style?: CSSProperties;
  bg?: string;
}> = ({ children, color, progress, fontSize = 96, rotate = -6, style, bg = "transparent" }) => {
  if (progress <= 0) return null;
  const scale = 1.55 - 0.55 * progress;
  const opacity = Math.min(1, progress * 3);
  return (
    <div
      style={{
        display: "inline-block",
        border: `${Math.max(4, Math.round(fontSize * 0.07))}px solid ${color}`,
        borderRadius: Math.round(fontSize * 0.06),
        padding: `${fontSize * 0.08}px ${fontSize * 0.3}px ${fontSize * 0.1}px`,
        color,
        background: bg,
        fontFamily: FONT.sans,
        fontWeight: 700,
        fontSize,
        lineHeight: 1,
        letterSpacing: "-0.02em",
        whiteSpace: "nowrap",
        opacity,
        scale: String(scale),
        rotate: `${rotate}deg`,
        transformOrigin: "50% 50%",
        zIndex: 30,
        ...style,
      }}
    >
      {children}
    </div>
  );
};

export const Chip: React.FC<{
  children: ReactNode;
  tone?: "ok" | "stamp" | "neutral" | "night";
  progress?: number;
  style?: CSSProperties;
  size?: number;
}> = ({ children, tone = "neutral", progress = 1, style, size = 26 }) => {
  if (progress <= 0) return null;
  const tones = {
    ok: { bg: "rgba(34,104,74,0.10)", border: "rgba(34,104,74,0.55)", color: C.ok },
    stamp: { bg: "rgba(155,45,38,0.08)", border: "rgba(155,45,38,0.55)", color: C.stamp },
    neutral: { bg: C.sheet, border: C.ruleStrong, color: C.ink2 },
    night: { bg: "rgba(233,238,233,0.04)", border: "rgba(233,238,233,0.22)", color: C.nightInk2 },
  } as const;
  const t = tones[tone];
  return (
    <div
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 10,
        background: t.bg,
        border: `1.5px solid ${t.border}`,
        color: t.color,
        borderRadius: 3,
        padding: `${Math.round(size * 0.34)}px ${Math.round(size * 0.7)}px`,
        fontFamily: FONT.sans,
        fontWeight: 500,
        fontSize: size,
        lineHeight: 1,
        whiteSpace: "nowrap",
        opacity: Math.min(1, progress * 2.5),
        scale: String(0.9 + 0.1 * progress),
        ...style,
      }}
    >
      {children}
    </div>
  );
};

/** Light "day register" background: ledger grid and slow drifting washes. */
export const LightBG: React.FC<{ frame: number }> = ({ frame }) => {
  const t = frame / 30;
  return (
    <div style={{ position: "absolute", inset: 0, background: C.paper, overflow: "hidden" }}>
      <div
        style={{
          position: "absolute",
          inset: -260,
          background:
            "radial-gradient(45% 50% at 50% 50%, rgba(255,255,255,0.85), rgba(255,255,255,0) 70%)",
          translate: `${Math.sin(t * 0.5) * 60}px ${Math.cos(t * 0.4) * 40}px`,
        }}
      />
      <div
        style={{
          position: "absolute",
          width: 1050,
          height: 1050,
          borderRadius: "50%",
          background: "rgba(34,104,74,0.16)",
          filter: "blur(130px)",
          left: 980 + Math.sin(t * 0.45) * 110,
          top: -260 + Math.cos(t * 0.37) * 80,
        }}
      />
      <div
        style={{
          position: "absolute",
          width: 760,
          height: 760,
          borderRadius: "50%",
          background: "rgba(240,196,120,0.20)",
          filter: "blur(120px)",
          left: -220 + Math.cos(t * 0.42) * 90,
          top: 620 + Math.sin(t * 0.33) * 70,
        }}
      />
      <div
        style={{
          position: "absolute",
          inset: 0,
          backgroundImage:
            "linear-gradient(rgba(22,32,28,0.055) 1px, transparent 1px), linear-gradient(90deg, rgba(22,32,28,0.055) 1px, transparent 1px)",
          backgroundSize: "72px 72px",
          backgroundPosition: `${-frame * 0.15}px 36px`,
        }}
      />
      <div
        style={{
          position: "absolute",
          inset: 0,
          background:
            "radial-gradient(120% 120% at 50% 50%, rgba(231,233,227,0) 55%, rgba(22,32,28,0.12) 100%)",
        }}
      />
    </div>
  );
};

/** Dark "night register" background with a deep green glow. */
export const DarkBG: React.FC<{ frame: number }> = ({ frame }) => {
  const t = frame / 30;
  return (
    <div style={{ position: "absolute", inset: 0, background: C.night, overflow: "hidden" }}>
      <div
        style={{
          position: "absolute",
          width: 1900,
          height: 1000,
          borderRadius: "50%",
          background: "radial-gradient(closest-side, rgba(52,120,86,0.55), rgba(52,120,86,0))",
          left: 10 + Math.sin(t * 0.4) * 80,
          top: 480 + Math.cos(t * 0.35) * 40,
          filter: "blur(30px)",
        }}
      />
      <div
        style={{
          position: "absolute",
          width: 900,
          height: 520,
          borderRadius: "50%",
          background: "radial-gradient(closest-side, rgba(16,66,48,0.7), rgba(16,66,48,0))",
          left: 560 + Math.sin(t * 0.5 + 1) * 60,
          top: 700,
          filter: "blur(40px)",
        }}
      />
      <div
        style={{
          position: "absolute",
          inset: 0,
          backgroundImage:
            "linear-gradient(rgba(233,238,233,0.055) 1px, transparent 1px), linear-gradient(90deg, rgba(233,238,233,0.055) 1px, transparent 1px)",
          backgroundSize: "72px 72px",
          backgroundPosition: "36px 36px",
        }}
      />
      <div
        style={{
          position: "absolute",
          inset: 0,
          background:
            "radial-gradient(120% 120% at 50% 45%, rgba(11,18,16,0) 40%, rgba(4,8,7,0.6) 100%)",
        }}
      />
    </div>
  );
};

/** App screenshot inside a slim window frame. */
export const WindowCard: React.FC<{
  file: string;
  title: string;
  width: number;
  style?: CSSProperties;
}> = ({ file, title, width, style }) => (
  <div
    style={{
      position: "absolute",
      width,
      borderRadius: 6,
      overflow: "hidden",
      border: `1.5px solid ${C.rule}`,
      background: C.sheet,
      boxShadow: "0 34px 90px rgba(22,32,28,0.22), 0 4px 14px rgba(22,32,28,0.10)",
      ...style,
    }}
  >
    <div
      style={{
        height: 44,
        background: C.sheet2,
        borderBottom: `1px solid ${C.rule}`,
        display: "flex",
        alignItems: "center",
        gap: 9,
        padding: "0 18px",
      }}
    >
      {[0, 1, 2].map((i) => (
        <div
          key={i}
          style={{
            width: 11,
            height: 11,
            borderRadius: "50%",
            background: i === 0 ? C.stamp : C.ruleStrong,
            opacity: i === 0 ? 0.85 : 0.8,
          }}
        />
      ))}
      <div
        style={{
          marginLeft: 14,
          fontFamily: FONT.mono,
          fontSize: 17,
          color: C.ink2,
          letterSpacing: "0.01em",
        }}
      >
        {title}
      </div>
    </div>
    <Img src={staticFile(file)} style={{ display: "block", width: "100%" }} />
  </div>
);

/** Brand lockup for the top-left corner of content scenes. */
export const MiniBrand: React.FC<{ dark?: boolean; style?: CSSProperties }> = ({
  dark = false,
  style,
}) => (
  <div
    style={{
      position: "absolute",
      left: 120,
      top: 64,
      display: "flex",
      alignItems: "center",
      gap: 12,
      ...style,
    }}
  >
    <GhostMark size={30} color={dark ? C.nightInk : C.ink} />
    <span
      style={{
        fontFamily: FONT.sans,
        fontWeight: 700,
        fontSize: 26,
        letterSpacing: "-0.02em",
        color: dark ? C.nightInk : C.ink,
      }}
    >
      GhostBackup
    </span>
  </div>
);
