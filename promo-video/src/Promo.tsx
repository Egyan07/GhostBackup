import { Audio } from "@remotion/media";
import { loadFont } from "@remotion/fonts";
import { AbsoluteFill, Sequence, staticFile } from "remotion";
import {
  S1Open,
  S2Words,
  S3Dashboard,
  S4Ransomware,
  S5Restore,
  S6Console,
  S7Stack,
  S8End,
} from "./scenes";
import { C } from "./theme";

await Promise.all([
  loadFont({
    family: "Archivo",
    url: staticFile("fonts/archivo-400-700-latin.woff2"),
    weight: "400 700",
  }),
  loadFont({
    family: "IBM Plex Mono",
    url: staticFile("fonts/ibm-plex-mono-400-latin.woff2"),
    weight: "400",
  }),
  loadFont({
    family: "IBM Plex Mono",
    url: staticFile("fonts/ibm-plex-mono-500-latin.woff2"),
    weight: "500",
  }),
]);

// Scene starts in frames at 30 fps. Must match scripts/make_audio.py CUTS.
const T = {
  open: 0,
  words: 72,
  dashboard: 216,
  ransomware: 348,
  restore: 486,
  console: 606,
  stack: 696,
  end: 798,
  total: 960,
};

export const Promo: React.FC = () => (
  <AbsoluteFill style={{ background: C.paper }}>
    <Audio src={staticFile("audio/soundtrack.wav")} />

    <Sequence from={T.open} durationInFrames={T.words - T.open}>
      <S1Open />
    </Sequence>
    <Sequence from={T.words} durationInFrames={T.dashboard - T.words}>
      <S2Words />
    </Sequence>
    <Sequence from={T.dashboard} durationInFrames={T.ransomware - T.dashboard}>
      <S3Dashboard />
    </Sequence>
    <Sequence from={T.ransomware} durationInFrames={T.restore - T.ransomware}>
      <S4Ransomware />
    </Sequence>
    <Sequence from={T.restore} durationInFrames={T.console - T.restore}>
      <S5Restore />
    </Sequence>
    <Sequence from={T.console} durationInFrames={T.stack - T.console}>
      <S6Console />
    </Sequence>
    <Sequence from={T.stack} durationInFrames={T.end - T.stack}>
      <S7Stack />
    </Sequence>
    <Sequence from={T.end} durationInFrames={T.total - T.end}>
      <S8End />
    </Sequence>
  </AbsoluteFill>
);
