# GhostBackup promo video

32-second, 1080p, 30 fps promo for GhostBackup, made with Remotion.

- Brand colours and fonts follow `DESIGN.md` (copper day/night register, Archivo and IBM Plex Mono).
- Music and sound effects are original: `scripts/make_audio.py` renders `public/audio/soundtrack.wav` with numpy. No third-party audio.
- Screenshots in `public/screenshots/` come from the GhostBackup 4.2.0 desktop app (Settings, Dashboard, Restore, Backup Config) and the central console.
- Scenes live in `src/scenes.tsx`. The timeline and audio cues line up (`src/Promo.tsx` and the cue lists at the top of `scripts/make_audio.py`).

## Commands

```console
npm install
npm run lint
npx remotion render GhostBackupPromo out/GhostBackup-promo.mp4 --codec=h264 --crf=20 --audio-codec=aac
```

The rendered file is copied to `assets/GhostBackup-promo.mp4` for the README. `out/` is ignored by git.

To change the music:

```console
python scripts/make_audio.py
```
