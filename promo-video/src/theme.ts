import { Easing, interpolate, spring } from "remotion";

export const FPS = 30;
export const WIDTH = 1920;
export const HEIGHT = 1080;

export const C = {
  paper: "#e7e9e3",
  sheet: "#f9faf6",
  sheet2: "#eff1ea",
  ink: "#16201c",
  ink2: "#54615b",
  ink3: "#6b776f",
  rule: "#d5d9cf",
  ruleStrong: "#b9bfb3",
  stamp: "#9b2d26",
  ok: "#22684a",
  warn: "#8a5a12",
  night: "#0b1210",
  nightSheet: "#111916",
  nightInk: "#e9eee9",
  nightInk2: "#a0ada6",
  nightInk3: "#86948d",
  nightRule: "#24312c",
  nightStamp: "#c2564c",
  nightOk: "#63b98c",
};

export const FONT = {
  sans: '"Archivo", sans-serif',
  mono: '"IBM Plex Mono", monospace',
};

export const clampOpts = {
  extrapolateLeft: "clamp",
  extrapolateRight: "clamp",
} as const;

export const easeOut = Easing.bezier(0.16, 1, 0.3, 1);

export const tween = (
  frame: number,
  start: number,
  duration: number,
  from: number,
  to: number,
  easing: (t: number) => number = easeOut,
) =>
  interpolate(frame, [start, start + duration], [from, to], {
    ...clampOpts,
    easing,
  });

export const spr = (frame: number, start: number, damping = 16, stiffness = 140) =>
  spring({
    frame: Math.max(0, frame - start),
    fps: FPS,
    config: { damping, mass: 0.6, stiffness },
  });

/** Visible 0..1 with a quick fade in and fade out inside a local window. */
export const inOut = (frame: number, start: number, end: number, fadeIn = 8, fadeOut = 6) => {
  const a = tween(frame, start, fadeIn, 0, 1);
  const b = tween(frame, end - fadeOut, fadeOut, 0, 1);
  return a * (1 - b);
};
