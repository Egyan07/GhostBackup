import type { CSSProperties } from "react";
import { Easing, interpolate, useCurrentFrame } from "remotion";
import {
  Chip,
  Cursor,
  DarkBG,
  GhostMark,
  LightBG,
  MiniBrand,
  Stamp,
  WindowCard,
} from "./components";
import { C, FONT, spr, tween } from "./theme";

const rise = (opacity: number, dist = 36): CSSProperties => ({
  opacity,
  translate: `0 ${dist * (1 - opacity)}px`,
});

// ── 1. Cold open (0.0 - 2.4 s) ───────────────────────────────────────────────

export const S1Open: React.FC = () => {
  const f = useCurrentFrame();
  const mark = spr(f, 0, 14, 130);
  const word = tween(f, 4, 20, 0, 1);
  const tag = tween(f, 18, 16, 0, 1);
  const chip = spr(f, 28, 12, 160);
  const out = tween(f, 60, 12, 0, 1);

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden" }}>
      <LightBG frame={f} />
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          opacity: 1 - out,
          translate: `0 ${-46 * out}px`,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 38 }}>
          <GhostMark
            size={172}
            color={C.ink}
            style={{
              opacity: Math.min(1, mark * 2),
              scale: String(0.55 + 0.45 * mark),
              translate: `0 ${22 * (1 - mark)}px`,
              rotate: `${-8 * (1 - mark)}deg`,
            }}
          />
          <div
            style={{
              fontFamily: FONT.sans,
              fontWeight: 700,
              fontSize: 172,
              lineHeight: 1,
              letterSpacing: "-0.02em",
              color: C.ink,
              ...rise(word, 46),
            }}
          >
            GhostBackup
          </div>
        </div>
        <div
          style={{
            marginTop: 36,
            fontFamily: FONT.sans,
            fontSize: 46,
            color: C.ink2,
            letterSpacing: "-0.01em",
            ...rise(tag, 26),
          }}
        >
          Encrypted backup that proves itself.
        </div>
        <div
          style={{
            marginTop: 40,
            opacity: Math.min(1, chip * 2),
            scale: String(0.7 + 0.3 * chip),
            rotate: "-2deg",
            border: `2px solid ${C.stamp}`,
            color: C.stamp,
            background: "rgba(155,45,38,0.06)",
            borderRadius: 4,
            padding: "9px 20px",
            fontFamily: FONT.mono,
            fontWeight: 500,
            fontSize: 26,
          }}
        >
          v4.2.0
        </div>
      </div>
    </div>
  );
};

// ── 2. Kinetic words (2.4 - 7.2 s) ──────────────────────────────────────────

const WORDS = [
  { word: "Encrypted", label: "AES-256-GCM" },
  { word: "Deduplicated", label: "zstd + content chunks" },
  { word: "Verified", label: "xxHash on every copy" },
  { word: "Restorable", label: "any date. any version." },
];

const SLOT = 36;

export const S2Words: React.FC = () => {
  const f = useCurrentFrame();
  const idx = Math.min(WORDS.length - 1, Math.floor(f / SLOT));
  const local = f - idx * SLOT;
  const item = WORDS[idx];

  const enter = tween(local, 0, 12, 0, 1);
  const exit = tween(local, 30, 6, 0, 1);
  const boxIn = tween(local, 4, 10, 0, 1);
  const labelIn = tween(local, 8, 8, 0, 1);
  const cursorIn = tween(local, 5, 10, 0, 1);

  const corner: CSSProperties = {
    position: "absolute",
    width: 13,
    height: 13,
    background: C.paper,
    border: `2.5px solid ${C.stamp}`,
  };

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden" }}>
      <LightBG frame={f + 72} />
      <MiniBrand />
      <div
        style={{
          position: "absolute",
          right: 120,
          top: 66,
          fontFamily: FONT.mono,
          fontSize: 24,
          color: C.ink3,
        }}
      >
        {String(idx + 1).padStart(2, "0")} / 04
      </div>

      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
      >
        <div
          style={{
            position: "relative",
            display: "inline-block",
            opacity: Math.min(1, enter * 1.8) * (1 - exit),
            translate: `0 ${52 * (1 - enter) - 70 * exit}px`,
            scale: String((0.86 + 0.14 * enter) * (1 + 0.04 * exit)),
          }}
        >
          {/* red selection frame */}
          <div
            style={{
              position: "absolute",
              inset: "-20px -42px -24px",
              border: `3px solid ${C.stamp}`,
              opacity: boxIn,
              scale: `${0.96 + 0.04 * boxIn}`,
            }}
          />
          <div style={{ ...corner, top: -27, left: -49, opacity: boxIn }} />
          <div style={{ ...corner, top: -27, right: -49, opacity: boxIn }} />
          <div style={{ ...corner, bottom: -31, left: -49, opacity: boxIn }} />
          <div style={{ ...corner, bottom: -31, right: -49, opacity: boxIn }} />
          <div
            style={{
              position: "absolute",
              left: -42,
              top: -62,
              background: C.stamp,
              color: C.paper,
              fontFamily: FONT.mono,
              fontWeight: 500,
              fontSize: 22,
              lineHeight: 1,
              padding: "6px 14px",
              borderRadius: 2,
              whiteSpace: "nowrap",
              opacity: labelIn,
              translate: `0 ${10 * (1 - labelIn)}px`,
            }}
          >
            {item.label}
          </div>

          <div
            style={{
              fontFamily: FONT.sans,
              fontWeight: 700,
              fontSize: 196,
              lineHeight: 1.04,
              letterSpacing: "-0.02em",
              color: C.ink,
              whiteSpace: "nowrap",
            }}
          >
            {item.word}
            <span style={{ color: C.stamp }}>.</span>
          </div>

          <div
            style={{
              position: "absolute",
              right: -76,
              bottom: -64,
              opacity: cursorIn,
              translate: `${38 * (1 - cursorIn)}px ${32 * (1 - cursorIn)}px`,
            }}
          >
            <Cursor x={0} y={0} size={52} />
          </div>
        </div>
      </div>
    </div>
  );
};

// ── 3. Dashboard (7.2 - 11.6 s) ─────────────────────────────────────────────

export const S3Dashboard: React.FC = () => {
  const f = useCurrentFrame();
  const enter = spr(f, 0, 18, 95);
  const cardOpacity = tween(f, 0, 14, 0, 1);
  const cardX = interpolate(enter, [0, 1], [190, 0]);
  const cardRot = interpolate(enter, [0, 1], [-9, -2.5]);
  const zoom = 1 + 0.022 * (f / 132);

  const h1 = tween(f, 6, 16, 0, 1);
  const h2 = tween(f, 30, 18, 0, 1);
  const underline = tween(f, 48, 12, 0, 1);
  const sub = tween(f, 52, 16, 0, 1);
  const chip1 = spr(f, 60, 14, 150);
  const chip2 = spr(f, 68, 14, 150);
  const chip3 = spr(f, 76, 14, 150);
  const verified = spr(f, 72, 10, 170);

  // Cursor: glides to "Verify now" and clicks (audio click at 8.9 s = f51).
  const curIn = tween(f, 32, 10, 0, 1);
  const ct = tween(f, 36, 15, 0, 1, Easing.bezier(0.33, 1, 0.68, 1));
  const cx = 1810 + (1707 - 1810) * ct;
  const cy = 660 + (362 - 660) * ct;

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden" }}>
      <LightBG frame={f + 144} />
      <MiniBrand />

      <div style={{ position: "absolute", left: 120, top: 168, width: 600 }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 12,
            fontFamily: FONT.mono,
            fontSize: 25,
            color: C.ink2,
            ...rise(tween(f, 2, 12, 0, 1), 20),
          }}
        >
          <div style={{ width: 11, height: 11, background: C.stamp, borderRadius: 2 }} />
          Daily at 02:00 · Europe/London
        </div>

        <div
          style={{
            marginTop: 26,
            fontFamily: FONT.sans,
            fontWeight: 700,
            fontSize: 106,
            lineHeight: 0.98,
            letterSpacing: "-0.02em",
            color: C.ink,
          }}
        >
          <div style={rise(h1, 44)}>Set it once.</div>
          <div style={{ ...rise(h2, 44), marginTop: 10 }}>
            It runs
            <br />
            <span style={{ position: "relative", display: "inline-block" }}>
              every night.
              <span
                style={{
                  position: "absolute",
                  left: 0,
                  right: 0,
                  bottom: 4,
                  height: 11,
                  background: C.stamp,
                  scale: `${underline} 1`,
                  transformOrigin: "left center",
                }}
              />
            </span>
          </div>
        </div>

        <div
          style={{
            marginTop: 34,
            fontFamily: FONT.sans,
            fontSize: 30,
            lineHeight: 1.38,
            color: C.ink2,
            width: 540,
            ...rise(sub, 24),
          }}
        >
          Scheduled runs, a live file watcher and VSS snapshots for open files.
        </div>

        <div style={{ marginTop: 32, display: "flex", flexWrap: "wrap", gap: 13 }}>
          <Chip tone="ok" progress={chip1} size={25}>
            AES-256-GCM on
          </Chip>
          <Chip tone="ok" progress={chip2} size={25}>
            Service installed
          </Chip>
          <Chip tone="ok" progress={chip3} size={25}>
            351 files OK
          </Chip>
        </div>
      </div>

      <div
        style={{
          position: "absolute",
          left: 760,
          top: 150,
          width: 1020,
          opacity: cardOpacity,
          translate: `${cardX}px 0`,
          rotate: `${cardRot}deg`,
          scale: String(zoom),
        }}
      >
        <WindowCard
          file="screenshots/Dashboard.png"
          title="GhostBackup — Dashboard"
          width={1020}
          style={{ position: "relative" }}
        />
        <div style={{ position: "absolute", right: 34, bottom: 36 }}>
          <Stamp color={C.stamp} progress={verified} fontSize={76} rotate={-7}>
            Verified
          </Stamp>
        </div>
      </div>

      <Cursor x={cx} y={cy} opacity={curIn} pressed={f >= 50 && f < 57} />
    </div>
  );
};

// ── 4. Ransomware guard, dark (11.6 - 16.2 s) ───────────────────────────────

const TYPED = "1,842 files changed in one run";

export const S4Ransomware: React.FC = () => {
  const f = useCurrentFrame();
  const enter = spr(f, 0, 18, 100);
  const cardX = interpolate(enter, [0, 1], [170, 0]);
  const cardRot = interpolate(enter, [0, 1], [8, 2.5]);

  const typedCount = Math.round(tween(f, 4, 24, 0, TYPED.length, Easing.linear));
  const shown = TYPED.slice(0, typedCount);
  const line1 = tween(f, 8, 16, 0, 1);
  const line2 = tween(f, 16, 16, 0, 1);
  const sub = tween(f, 24, 16, 0, 1);
  const paused = spr(f, 54, 10, 170);
  const note = tween(f, 72, 14, 0, 1);
  const resumed = spr(f, 129, 10, 180);

  // Cursor: glides to "Save security" and clicks (audio click at 15.1 s = f105).
  const curIn = tween(f, 84, 10, 0, 1);
  const ct = tween(f, 86, 19, 0, 1, Easing.bezier(0.33, 1, 0.68, 1));
  const cx = 1580 + (1776 - 1580) * ct;
  const cy = 700 + (298 - 700) * ct;

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden" }}>
      <DarkBG frame={f + 348} />
      <MiniBrand dark />

      <div style={{ position: "absolute", left: 120, top: 152, width: 900 }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 12,
            fontFamily: FONT.mono,
            fontSize: 29,
            color: C.nightInk2,
            ...rise(tween(f, 2, 10, 0, 1), 18),
          }}
        >
          <span style={{ color: C.nightStamp, fontWeight: 500 }}>02:14</span>
          <span>·</span>
          <span>{shown}</span>
          {typedCount < TYPED.length && (
            <span
              style={{
                width: 3,
                height: 30,
                background: C.nightStamp,
                translate: "0 4px",
              }}
            />
          )}
        </div>

        <div
          style={{
            marginTop: 26,
            fontFamily: FONT.sans,
            fontWeight: 700,
            fontSize: 124,
            lineHeight: 0.96,
            letterSpacing: "-0.02em",
            color: C.nightInk,
          }}
        >
          <div style={rise(line1, 46)}>Ransomware</div>
          <div style={rise(line2, 46)}>
            hits<span style={{ color: C.nightStamp }}>.</span>
          </div>
        </div>

        <div
          style={{
            marginTop: 26,
            fontFamily: FONT.sans,
            fontSize: 32,
            lineHeight: 1.38,
            color: C.nightInk2,
            width: 760,
            ...rise(sub, 22),
          }}
        >
          Mass changes, ransom extensions and canary files trip the guard before
          a backup runs.
        </div>

        <div style={{ marginTop: 34 }}>
          <Stamp
            color={C.nightStamp}
            progress={paused}
            fontSize={118}
            rotate={-4}
            bg="rgba(194,86,76,0.08)"
          >
            PAUSED.
          </Stamp>
        </div>

        <div
          style={{
            marginTop: 22,
            fontFamily: FONT.sans,
            fontSize: 30,
            color: C.nightInk,
            ...rise(note, 18),
          }}
        >
          Backups paused · cloud sync paused · nothing deleted.
        </div>
      </div>

      <div
        style={{
          position: "absolute",
          left: 1070,
          top: 190,
          width: 760,
          opacity: tween(f, 0, 14, 0, 1),
          translate: `${cardX}px 0`,
          rotate: `${cardRot}deg`,
        }}
      >
        <WindowCard
          file="screenshots/Security.png"
          title="GhostBackup — Settings"
          width={760}
          style={{ position: "relative" }}
        />
        <div style={{ position: "absolute", right: 24, bottom: 26 }}>
          <Stamp
            color={C.nightOk}
            progress={resumed}
            fontSize={58}
            rotate={4}
            bg="rgba(11,18,16,0.9)"
          >
            Resumed
          </Stamp>
        </div>
      </div>

      <Cursor x={cx} y={cy} opacity={curIn} pressed={f >= 104 && f < 111} />
    </div>
  );
};

// ── 5. Restore (16.2 - 20.2 s) ──────────────────────────────────────────────

export const S5Restore: React.FC = () => {
  const f = useCurrentFrame();
  const enter = spr(f, 0, 18, 100);
  const cardX = interpolate(enter, [0, 1], [-170, 0]);
  const cardRot = interpolate(enter, [0, 1], [-8, 2.5]);
  const zoom = 1 + 0.02 * (f / 120);

  const label = tween(f, 4, 12, 0, 1);
  const h1 = tween(f, 8, 14, 0, 1);
  const h2 = tween(f, 20, 16, 0, 1);
  const underline = tween(f, 32, 12, 0, 1);
  const sub = tween(f, 34, 16, 0, 1);
  const chip1 = spr(f, 44, 14, 150);
  const chip2 = spr(f, 52, 14, 150);
  const chip3 = spr(f, 60, 14, 150);
  const verified = spr(f, 66, 10, 170);

  // Cursor: glides to a run row and clicks (audio click at 17.2 s = f30).
  const curIn = tween(f, 12, 10, 0, 1);
  const ct = tween(f, 14, 16, 0, 1, Easing.bezier(0.33, 1, 0.68, 1));
  const cx = 740 + (457 - 740) * ct;
  const cy = 700 + (402 - 700) * ct;

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden" }}>
      <LightBG frame={f + 486} />
      <MiniBrand />

      <div
        style={{
          position: "absolute",
          left: 110,
          top: 186,
          width: 980,
          opacity: tween(f, 0, 14, 0, 1),
          translate: `${cardX}px 0`,
          rotate: `${cardRot}deg`,
          scale: String(zoom),
        }}
      >
        <WindowCard
          file="screenshots/Restore.png"
          title="GhostBackup — Restore"
          width={980}
          style={{ position: "relative" }}
        />
        <div style={{ position: "absolute", right: 28, bottom: 30 }}>
          <Stamp color={C.stamp} progress={verified} fontSize={70} rotate={-7}>
            Verified
          </Stamp>
        </div>
      </div>

      <div style={{ position: "absolute", left: 1170, top: 176, width: 650 }}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 12,
            fontFamily: FONT.mono,
            fontSize: 25,
            color: C.stamp,
            ...rise(label, 18),
          }}
        >
          <div style={{ width: 11, height: 11, background: C.stamp, borderRadius: 2 }} />
          Restore
        </div>

        <div
          style={{
            marginTop: 24,
            fontFamily: FONT.sans,
            fontWeight: 700,
            fontSize: 112,
            lineHeight: 0.98,
            letterSpacing: "-0.02em",
            color: C.ink,
          }}
        >
          <div style={rise(h1, 44)}>Lost it?</div>
          <div style={{ ...rise(h2, 44), marginTop: 10 }}>
            Get it{" "}
            <span style={{ position: "relative", display: "inline-block" }}>
              back.
              <span
                style={{
                  position: "absolute",
                  left: 0,
                  right: 0,
                  bottom: 4,
                  height: 11,
                  background: C.stamp,
                  scale: `${underline} 1`,
                  transformOrigin: "left center",
                }}
              />
            </span>
          </div>
        </div>

        <div
          style={{
            marginTop: 34,
            fontFamily: FONT.sans,
            fontSize: 31,
            lineHeight: 1.38,
            color: C.ink2,
            width: 580,
            ...rise(sub, 24),
          }}
        >
          One file. An earlier version. The whole folder. A full disk. Every
          restored file is checked against its backup hash.
        </div>

        <div style={{ marginTop: 30, display: "flex", flexWrap: "wrap", gap: 13 }}>
          <Chip tone="stamp" progress={chip1} size={25}>
            Dry run first
          </Chip>
          <Chip tone="ok" progress={chip2} size={25}>
            Hash checked
          </Chip>
          <Chip tone="neutral" progress={chip3} size={25}>
            Recovery media
          </Chip>
        </div>
      </div>

      <Cursor x={cx} y={cy} opacity={curIn} pressed={f >= 29 && f < 36} />
    </div>
  );
};

// ── 6. Central console, dark (20.2 - 23.2 s) ────────────────────────────────

export const S6Console: React.FC = () => {
  const f = useCurrentFrame();
  const enter = spr(f, 4, 18, 95);
  const cardY = interpolate(enter, [0, 1], [150, 0]);
  const cardRot = interpolate(enter, [0, 1], [4, -1.5]);
  const zoom = 1 + 0.02 * (f / 90);

  const h1 = tween(f, 3, 16, 0, 1);
  const sub = tween(f, 14, 14, 0, 1);
  const online = spr(f, 48, 10, 170);

  // Cursor: glides to "Refresh" and clicks (audio click at 21.2 s = f30).
  const curIn = tween(f, 14, 10, 0, 1);
  const ct = tween(f, 16, 14, 0, 1, Easing.bezier(0.33, 1, 0.68, 1));
  const cx = 1580 + (1388 - 1580) * ct;
  const cy = 690 + (467 - 690) * ct;

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden" }}>
      <DarkBG frame={f + 606} />
      <MiniBrand dark />

      <div style={{ position: "absolute", left: 120, top: 128, width: 1150 }}>
        <div
          style={{
            fontFamily: FONT.sans,
            fontWeight: 700,
            fontSize: 96,
            lineHeight: 1,
            letterSpacing: "-0.02em",
            color: C.nightInk,
            whiteSpace: "nowrap",
            ...rise(h1, 38),
          }}
        >
          Every PC. One console<span style={{ color: C.nightStamp }}>.</span>
        </div>
        <div
          style={{
            marginTop: 16,
            fontFamily: FONT.sans,
            fontSize: 29,
            lineHeight: 1.35,
            color: C.nightInk2,
            width: 900,
            ...rise(sub, 20),
          }}
        >
          Heartbeats, open alerts and run history from every backup PC.
        </div>
      </div>

      <div
        style={{
          position: "absolute",
          right: 120,
          top: 150,
          textAlign: "right",
          fontFamily: FONT.mono,
          fontSize: 24,
          lineHeight: 1.55,
          color: C.nightInk2,
          ...rise(tween(f, 8, 14, 0, 1), 16),
        }}
      >
        TOTP MFA · SSO
        <br />
        Admin · Operator · Viewer
      </div>

      <div
        style={{
          position: "absolute",
          left: 460,
          top: 276,
          width: 1000,
          opacity: tween(f, 4, 14, 0, 1),
          translate: `0 ${cardY}px`,
          rotate: `${cardRot}deg`,
          scale: String(zoom),
        }}
      >
        <WindowCard
          file="screenshots/Console Overview.png"
          title="GhostBackup — Central Console"
          width={1000}
          style={{ position: "relative" }}
        />
        <div style={{ position: "absolute", right: 26, top: 60 }}>
          <Stamp
            color={C.nightOk}
            progress={online}
            fontSize={58}
            rotate={4}
            bg="rgba(11,18,16,0.9)"
          >
            Online
          </Stamp>
        </div>
      </div>

      <Cursor x={cx} y={cy} opacity={curIn} pressed={f >= 29 && f < 36} />
    </div>
  );
};

// ── 7. Copies + retention (23.2 - 26.6 s) ───────────────────────────────────

const ROWS: { n: string; text: string; sub?: string; start: number; top: number }[] = [
  { n: "01", text: "Primary SSD + second SSD.", start: 8, top: 222 },
  {
    n: "02",
    text: "S3-compatible cloud.",
    sub: "Backblaze B2 · Cloudflare R2 · Wasabi · AWS S3 · MinIO",
    start: 26,
    top: 312,
  },
  { n: "03", text: "Offline drive copy. Auto-ejected.", start: 44, top: 478 },
  { n: "04", text: "7-year retention. PDF health reports.", start: 62, top: 578 },
];

export const S7Stack: React.FC = () => {
  const f = useCurrentFrame();
  const enter = spr(f, 12, 18, 100);
  const cardX = interpolate(enter, [0, 1], [150, 0]);
  const cardRot = interpolate(enter, [0, 1], [8, 3]);

  const label = tween(f, 2, 12, 0, 1);

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden" }}>
      <LightBG frame={f + 696} />
      <MiniBrand />

      <div
        style={{
          position: "absolute",
          left: 120,
          top: 146,
          display: "flex",
          alignItems: "center",
          gap: 12,
          fontFamily: FONT.mono,
          fontSize: 25,
          color: C.stamp,
          ...rise(label, 18),
        }}
      >
        <div style={{ width: 11, height: 11, background: C.stamp, borderRadius: 2 }} />
        One backup. Every copy.
      </div>

      {ROWS.map((row) => {
        const p = spr(f, row.start, 15, 150);
        return (
          <div
            key={row.n}
            style={{
              position: "absolute",
              left: 120,
              top: row.top,
              opacity: Math.min(1, p * 2),
              translate: `0 ${38 * (1 - p)}px`,
            }}
          >
            <div style={{ display: "flex", alignItems: "baseline", gap: 22 }}>
              <span
                style={{
                  fontFamily: FONT.mono,
                  fontWeight: 500,
                  fontSize: 26,
                  color: C.stamp,
                  width: 38,
                }}
              >
                {row.n}
              </span>
              <span
                style={{
                  fontFamily: FONT.sans,
                  fontWeight: 700,
                  fontSize: 62,
                  letterSpacing: "-0.02em",
                  lineHeight: 1,
                  color: C.ink,
                  whiteSpace: "nowrap",
                }}
              >
                {row.text}
              </span>
            </div>
            {row.sub && (
              <div
                style={{
                  marginLeft: 60,
                  marginTop: 14,
                  fontFamily: FONT.mono,
                  fontSize: 23,
                  color: C.ink2,
                  whiteSpace: "nowrap",
                }}
              >
                {row.sub}
              </div>
            )}
          </div>
        );
      })}

      <div
        style={{
          position: "absolute",
          left: 1340,
          top: 255,
          width: 480,
          opacity: tween(f, 12, 14, 0, 1),
          translate: `${cardX}px 0`,
          rotate: `${cardRot}deg`,
        }}
      >
        <WindowCard
          file="screenshots/Backup Config.png"
          title="GhostBackup — Backup Config"
          width={480}
          style={{ position: "relative" }}
        />
      </div>
    </div>
  );
};

// ── 8. End card (26.6 - 32.0 s) ─────────────────────────────────────────────

const FINAL_CHIPS = [
  "Free and open source",
  "MIT licensed",
  "Windows · Linux · macOS",
  "v4.2.1",
];

export const S8End: React.FC = () => {
  const f = useCurrentFrame();
  const mark = spr(f, 2, 14, 130);
  const word = tween(f, 4, 20, 0, 1);
  const tag = tween(f, 18, 16, 0, 1);
  const buttonIn = spr(f, 34, 16, 140);
  const note = tween(f, 92, 16, 0, 1);
  const out = tween(f, 150, 12, 0, 1);
  const bob = Math.sin((f / 30) * 1.7) * 5;

  // Cursor: glides to the GitHub button and clicks (audio click at 28.4 s = f54).
  const curIn = tween(f, 36, 8, 0, 1);
  const ct = tween(f, 38, 16, 0, 1, Easing.bezier(0.33, 1, 0.68, 1));
  const cx = 1480 + (1225 - 1480) * ct;
  const cy = 830 + (642 - 830) * ct;
  const press = f >= 54 && f < 60;

  return (
    <div style={{ position: "absolute", inset: 0, overflow: "hidden" }}>
      <DarkBG frame={f + 798} />
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          opacity: 1 - out,
          translate: `0 ${-30 * out}px`,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 30 }}>
          <GhostMark
            size={128}
            color={C.nightInk}
            style={{
              opacity: Math.min(1, mark * 2),
              scale: String(0.55 + 0.45 * mark),
              translate: `0 ${bob}px`,
            }}
          />
          <div
            style={{
              fontFamily: FONT.sans,
              fontWeight: 700,
              fontSize: 142,
              lineHeight: 1,
              letterSpacing: "-0.02em",
              color: C.nightInk,
              ...rise(word, 44),
            }}
          >
            GhostBackup
          </div>
        </div>

        <div
          style={{
            marginTop: 26,
            fontFamily: FONT.sans,
            fontSize: 46,
            color: C.nightInk2,
            letterSpacing: "-0.01em",
            ...rise(tag, 24),
          }}
        >
          Encrypted backup that proves itself.
        </div>

        <div
          style={{
            position: "relative",
            marginTop: 42,
            opacity: Math.min(1, buttonIn * 2),
            scale: String((0.86 + 0.14 * buttonIn) * (press ? 0.965 : 1)),
          }}
        >
          <div
            style={{
              background: C.nightInk,
              color: C.night,
              fontFamily: FONT.mono,
              fontWeight: 500,
              fontSize: 31,
              letterSpacing: "-0.01em",
              padding: "22px 44px",
              borderRadius: 4,
              whiteSpace: "nowrap",
            }}
          >
            github.com/Egyan07/GhostBackup
          </div>
        </div>

        <div
          style={{
            marginTop: 36,
            display: "flex",
            alignItems: "center",
            gap: 14,
          }}
        >
          {FINAL_CHIPS.map((c, i) => {
            const p = spr(f, 66 + i * 6, 14, 150);
            return (
              <Chip key={c} tone="night" progress={p} size={25}>
                {c}
              </Chip>
            );
          })}
        </div>

        <div
          style={{
            marginTop: 30,
            fontFamily: FONT.sans,
            fontSize: 26,
            color: C.nightInk3,
            ...rise(note, 16),
          }}
        >
          Built for an accounting firm. Free for everyone.
        </div>
      </div>

      <Cursor x={cx} y={cy} opacity={curIn} pressed={press} />
    </div>
  );
};
