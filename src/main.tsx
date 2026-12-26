/**
 * main.tsx — GhostBackup React Entry Point
 *
 * Renders the animated startup screen until the minimum intro has played
 * and the Python backend is confirmed healthy.
 */

import { createRoot } from "react-dom/client";
import { useState, useEffect } from "react";
import App from "./GhostBackup";
import ErrorBoundary from "./components/ErrorBoundary";
import SplashScreen from "./components/SplashScreen";
import "./splash.css";
import "./styles.css";

const BACKOFF_DELAYS = [200, 400, 800, 1500, 2500, 4000, 5000];
// Full intro is 6.8s; reveal just before the wings fade out at the end.
const SPLASH_MIN_MS = 6600;

function BackendProvider() {
  const [state, setState] = useState<"loading" | "ready" | "crashed">("loading");
  const [crashCode, setCrashCode] = useState<number | null>(null);
  const [introDone, setIntroDone] = useState(false);

  useEffect(() => {
    const id = setTimeout(() => setIntroDone(true), SPLASH_MIN_MS);
    return () => clearTimeout(id);
  }, []);

  const showMain = state === "ready" && introDone;

  // Add/remove splash-active class on body so splash.css styles
  // don't bleed into the main app layout
  useEffect(() => {
    document.body.classList.toggle("splash-active", !showMain);
    return () => document.body.classList.remove("splash-active");
  }, [showMain]);

  useEffect(() => {
    if (!window.ghostbackup) {
      setState("ready");
      return;
    }

    const unsubReady = window.ghostbackup.onBackendReady?.(() => {
      setState("ready");
    });

    const unsubCrash = window.ghostbackup.onBackendCrashed?.(({ exitCode }) => {
      setState("crashed");
      setCrashCode(exitCode);
    });

    // Poll with exponential backoff in case we missed the IPC ready event
    // (e.g. renderer loaded after backend was already running)
    let attempt = 0;
    let timeoutId: ReturnType<typeof setTimeout> | null = null;
    let cancelled = false;

    const poll = async () => {
      if (cancelled) return;
      try {
        const status = await window.ghostbackup!.backendStatus!();
        if (status.ready) {
          setState("ready");
          return;
        }
      } catch {
        // Backend not yet available — continue polling
      }
      const delay = BACKOFF_DELAYS[Math.min(attempt, BACKOFF_DELAYS.length - 1)];
      attempt++;
      timeoutId = setTimeout(poll, delay);
    };

    timeoutId = setTimeout(poll, 200);

    return () => {
      cancelled = true;
      if (timeoutId) clearTimeout(timeoutId);
      unsubReady?.();
      unsubCrash?.();
    };
  }, []);

  if (showMain)
    return (
      <ErrorBoundary>
        <App />
      </ErrorBoundary>
    );

  return <SplashScreen crashed={state === "crashed"} crashCode={crashCode} />;
}

createRoot(document.getElementById("root")!).render(<BackendProvider />);
