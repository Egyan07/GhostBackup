import { useEffect } from "react";

interface SplashScreenProps {
  crashed: boolean;
  crashCode: number | null;
}

export default function SplashScreen({ crashed, crashCode }: SplashScreenProps) {
  useEffect(() => {
    const canvas = document.getElementById("fx") as HTMLCanvasElement | null;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const reduce =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const colors = ["rgba(34,104,74,", "rgba(22,32,28,", "rgba(168,132,68,", "rgba(31,85,112,"];
    let W = 0;
    let H = 0;
    let dots: {
      x: number;
      y: number;
      r: number;
      vx: number;
      vy: number;
      c: string;
      a: number;
      ph: number;
    }[] = [];
    let raf = 0;

    function resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      W = window.innerWidth;
      H = window.innerHeight;
      canvas!.width = Math.round(W * dpr);
      canvas!.height = Math.round(H * dpr);
      canvas!.style.width = W + "px";
      canvas!.style.height = H + "px";
      ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function seed() {
      const count = Math.round(Math.min(52, Math.max(26, (W * H) / 26000)));
      dots = Array.from({ length: count }, (_, i) => ({
        x: Math.random() * W,
        y: Math.random() * H,
        r: 0.6 + Math.random() * 1.5,
        vx: (Math.random() - 0.5) * 0.05,
        vy: (Math.random() - 0.5) * 0.05,
        c: colors[i % colors.length],
        a: 0.1 + Math.random() * 0.2,
        ph: Math.random() * Math.PI * 2,
      }));
    }

    resize();
    seed();
    const onResize = () => {
      resize();
      seed();
    };
    window.addEventListener("resize", onResize);

    if (!reduce) {
      const start = performance.now();
      const frame = (now: number) => {
        const t = (now - start) / 1000;
        ctx!.clearRect(0, 0, W, H);
        for (const d of dots) {
          d.x += d.vx + Math.sin(t * 0.22 + d.ph) * 0.035;
          d.y += d.vy + Math.cos(t * 0.19 + d.ph) * 0.035;
          if (d.x < -24) d.x = W + 24;
          if (d.x > W + 24) d.x = -24;
          if (d.y < -24) d.y = H + 24;
          if (d.y > H + 24) d.y = -24;
          const a = d.a * (0.72 + 0.28 * Math.sin(t * 0.65 + d.ph));
          ctx!.fillStyle = d.c + a.toFixed(3) + ")";
          ctx!.beginPath();
          ctx!.arc(d.x, d.y, d.r, 0, Math.PI * 2);
          ctx!.fill();
        }
        const cx = W * 0.5;
        const cy = H * 0.37;
        const rx = Math.min(W * 0.35, 480);
        const ry = Math.min(H * 0.34, 290);
        for (let i = 0; i < 5; i++) {
          const ang = t * 0.055 + i * 1.2566;
          const x = cx + Math.cos(ang) * rx;
          const y = cy + Math.sin(ang) * ry * 0.72;
          const grad = ctx!.createLinearGradient(x, y, cx, cy);
          grad.addColorStop(0, "rgba(34,104,74,0)");
          grad.addColorStop(0.45, "rgba(34,104,74,0.09)");
          grad.addColorStop(1, "rgba(34,104,74,0)");
          ctx!.strokeStyle = grad;
          ctx!.lineWidth = 1;
          ctx!.beginPath();
          ctx!.moveTo(x, y);
          ctx!.quadraticCurveTo(
            cx + Math.cos(ang + 1.3) * rx * 0.55,
            cy + Math.sin(ang + 1.3) * ry * 0.48,
            cx,
            cy
          );
          ctx!.stroke();
        }
        raf = requestAnimationFrame(frame);
      };
      raf = requestAnimationFrame(frame);
    }

    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("resize", onResize);
    };
  }, []);

  return (
    <div className={`splash${crashed ? " is-crashed" : ""}`}>
      <canvas id="fx" aria-hidden="true"></canvas>
      <div className="gbx-bg-aurora">
        <i className="gbx-a1"></i>
        <i className="gbx-a2"></i>
        <i className="gbx-a3"></i>
      </div>
      <div className="gbx-bg-grid"></div>
      <svg className="gbx-watermark" viewBox="0 0 32 32" aria-hidden="true">
        <path
          fill="currentColor"
          fillRule="evenodd"
          d="M6 24.5V14a10 10 0 0 1 20 0v10.5Q23.5 20.4 21 24.5Q18.5 20.4 16 24.5Q13.5 20.4 11 24.5Q8.5 20.4 6 24.5Z M12.4 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z M19.6 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z"
        />
      </svg>
      <div className="gbx-vignette"></div>

      <header className="gbx-chrome">
        <span className="gbx-c-left">
          <i></i> GhostBackup
        </span>
        <span className="gbx-c-right">
          Encrypted <em>·</em> Verified <em>·</em> Recoverable
        </span>
      </header>

      <main className="gbx-stage">
        <div className="gbx-halo-ring gbx-r1"></div>
        <div className="gbx-halo-ring gbx-r2"></div>
        <div className="gbx-device-glow"></div>

        <span className="gbx-wire gbx-left"></span>
        <span className="gbx-wire gbx-right"></span>
        <div className="gbx-wing gbx-left">
          <div className="gbx-wing-in">
            <div className="gbx-wing-head">
              <span className="gbx-wh-ico">
                <svg
                  width="10"
                  height="10"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3L4 9.2" />
                  <path d="M4 5.2v4h4" />
                  <path d="M12 8v8" />
                </svg>
              </span>{" "}
              Restore point <span className="gbx-wh-dot"></span>
            </div>
            <div className="gbx-wing-title">
              39 files <em>Ready</em>
            </div>
            <div className="gbx-wing-sub">Latest snapshot · Verified checksums</div>
            <div className="gbx-wing-row">
              <span className="gbx-wf-ico">
                <svg
                  width="10"
                  height="10"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <path d="M4 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7Z" />
                </svg>
              </span>
              <div>
                <b>Invoice_03.txt</b>
                <span>Recovered from backup</span>
              </div>
              <span className="gbx-wcheck">
                <svg
                  width="8"
                  height="8"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="3"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="m5 12.5 4.5 4.5L19 7" />
                </svg>
              </span>
            </div>
          </div>
        </div>
        <div className="gbx-wing gbx-right">
          <div className="gbx-wing-in">
            <div className="gbx-wing-head">
              <span className="gbx-wh-ico">
                <svg
                  width="10"
                  height="10"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M12 3.2 19 6v5.4c0 4.2-2.7 7.7-7 9.4-4.3-1.7-7-5.2-7-9.4V6l7-2.8Z" />
                  <path d="m8.8 12 2.2 2.2 4.3-4.4" />
                </svg>
              </span>{" "}
              Protection <span className="gbx-wh-dot"></span>
            </div>
            <div className="gbx-wing-main">
              <div className="gbx-wing-ring">
                <b>100%</b>
              </div>
              <div>
                <div className="gbx-wing-title">Protected</div>
                <div className="gbx-wing-sub">
                  AES-256-GCM
                  <br />
                  All checks passed
                </div>
              </div>
            </div>
            <div className="gbx-wing-bars">
              <i style={{ height: "38%" }}></i>
              <i style={{ height: "56%" }}></i>
              <i style={{ height: "48%" }}></i>
              <i style={{ height: "70%" }}></i>
              <i style={{ height: "64%" }}></i>
              <i className="gbx-hi" style={{ height: "84%" }}></i>
              <i className="gbx-hi" style={{ height: "100%" }}></i>
            </div>
          </div>
        </div>

        <div className="gbx-device-stage">
          <div className="gbx-camera">
            <div className="gbx-floaty">
              <div className="gbx-device">
                <span className="gbx-device-sheen"></span>
                <aside className="gbx-side">
                  <div className="gbx-side-brand">
                    <svg width="18" height="18" viewBox="0 0 32 32">
                      <path
                        fill="currentColor"
                        fillRule="evenodd"
                        d="M6 24.5V14a10 10 0 0 1 20 0v10.5Q23.5 20.4 21 24.5Q18.5 20.4 16 24.5Q13.5 20.4 11 24.5Q8.5 20.4 6 24.5Z M12.4 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z M19.6 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z"
                      />
                    </svg>
                    <b>GhostBackup</b>
                  </div>
                  <nav className="gbx-nav">
                    <div className="gbx-nav-item gbx-active">
                      <svg
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <rect x="3.75" y="3.75" width="6.5" height="7.5" rx="1.6" />
                        <rect x="13.75" y="3.75" width="6.5" height="4.5" rx="1.6" />
                        <rect x="13.75" y="11.25" width="6.5" height="9" rx="1.6" />
                        <rect x="3.75" y="14.5" width="6.5" height="5.75" rx="1.6" />
                      </svg>
                      Dashboard
                    </div>
                    <div className="gbx-nav-item">
                      <svg
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <path d="M4 6.6h5.8M14.2 6.6H20M4 12h9.8M18.2 12H20M4 17.4h3.8M12.2 17.4H20" />
                        <circle cx="12" cy="6.6" r="2.1" />
                        <circle cx="16" cy="12" r="2.1" />
                        <circle cx="10" cy="17.4" r="2.1" />
                      </svg>
                      Backup Config
                    </div>
                    <div className="gbx-nav-item">
                      <svg
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <path d="M4.2 9.1h10.2a5.7 5.7 0 1 1-2.1 11H8.2" />
                        <path d="M8 5.2 4 9.1l4 4" />
                      </svg>
                      Restore
                    </div>
                    <div className="gbx-nav-item">
                      <svg
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3L4 9.2" />
                        <path d="M4 5.2v4h4" />
                        <path d="M12 8v4.4l2.8 1.7" />
                      </svg>
                      History
                    </div>
                    <div className="gbx-nav-item">
                      <svg
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <path d="M12 3.4 19 6v5.3c0 4.2-2.7 7.6-7 9.3-4.3-1.7-7-5.1-7-9.3V6l7-2.6Z" />
                        <path d="m9 12 2.1 2.1L15 10" />
                      </svg>
                      Protection
                    </div>
                    <div className="gbx-nav-item">
                      <svg
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      >
                        <path d="m12 3.4 1.55 1.15 1.9-.32.86 1.72 1.73.88-.33 1.9L18.85 12l-1.14 1.55.33 1.9-1.73.88-.86 1.72-1.9-.32L12 20.6l-1.55-1.15-1.9.32-.86-1.72-1.73-.88.33-1.9L5.15 12l1.14-1.55-.33-1.9 1.73-.88.86-1.72 1.9.32L12 3.4Z" />
                        <circle cx="12" cy="12" r="2.8" />
                      </svg>
                      Settings
                    </div>
                  </nav>
                  <div className="gbx-side-foot">
                    <span>v4.1</span>
                    <span className="gbx-p"></span>
                  </div>
                </aside>

                <section className="gbx-main gbx-screen">
                  <div className="gbx-main-top">
                    <b>Dashboard</b>
                    <span className="gbx-pill">Protected</span>
                  </div>
                  <div className="gbx-main-body">
                    <div className="gbx-hero-row">
                      <div className="gbx-card gbx-hero">
                        <div className="gbx-ring">
                          <svg width="26" height="26" viewBox="0 0 32 32">
                            <path
                              fill="currentColor"
                              fillRule="evenodd"
                              d="M6 24.5V14a10 10 0 0 1 20 0v10.5Q23.5 20.4 21 24.5Q18.5 20.4 16 24.5Q13.5 20.4 11 24.5Q8.5 20.4 6 24.5Z M12.4 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z M19.6 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z"
                            />
                          </svg>
                        </div>
                        <div className="gbx-hero-copy">
                          <b>Protected</b>
                          <span>
                            Last backup
                            <br />2 min ago
                          </span>
                          <em>AES-256</em>
                        </div>
                      </div>
                      <div className="gbx-card gbx-stat">
                        <div className="gbx-k">Files</div>
                        <div className="gbx-v">124</div>
                        <div className="gbx-spark">
                          <i></i>
                          <i></i>
                          <i></i>
                          <i></i>
                          <i></i>
                          <i></i>
                        </div>
                      </div>
                      <div className="gbx-card gbx-stat">
                        <div className="gbx-k">Data</div>
                        <div className="gbx-v">
                          1.2<small>GB</small>
                        </div>
                        <div className="gbx-sub">+38 MB today</div>
                      </div>
                    </div>
                    <div className="gbx-folders">
                      <div className="gbx-folders-title">
                        <b>Source folders</b>
                        <span>Last run · 09:41</span>
                      </div>
                      <div className="gbx-folder">
                        <span className="gbx-fi">
                          <svg
                            width="10"
                            height="10"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="2"
                          >
                            <path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2.2h7a2 2 0 0 1 2 2v7.8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2V7.5Z" />
                          </svg>
                        </span>
                        <span className="gbx-fn">Documents</span>
                        <span className="gbx-fm">86 files</span>
                        <span className="gbx-ok">
                          <svg
                            width="8"
                            height="8"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="3"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="m5 12.5 4.5 4.5L19 7" />
                          </svg>
                        </span>
                      </div>
                      <div className="gbx-folder">
                        <span className="gbx-fi">
                          <svg
                            width="10"
                            height="10"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="2"
                          >
                            <rect x="3.5" y="5" width="17" height="14" rx="2" />
                            <circle cx="8.5" cy="10" r="1.5" />
                            <path d="m4 17 5-4 3 2.5 4-3.5 4 5" />
                          </svg>
                        </span>
                        <span className="gbx-fn">Photos</span>
                        <span className="gbx-fm">24 files</span>
                        <span className="gbx-ok">
                          <svg
                            width="8"
                            height="8"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="3"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="m5 12.5 4.5 4.5L19 7" />
                          </svg>
                        </span>
                      </div>
                      <div className="gbx-folder">
                        <span className="gbx-fi">
                          <svg
                            width="10"
                            height="10"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="2"
                          >
                            <path d="M4 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7Z" />
                          </svg>
                        </span>
                        <span className="gbx-fn">Projects</span>
                        <span className="gbx-fm">14 files</span>
                        <span className="gbx-bar">
                          <i></i>
                        </span>
                        <span className="gbx-ok">
                          <svg
                            width="8"
                            height="8"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="3"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="m5 12.5 4.5 4.5L19 7" />
                          </svg>
                        </span>
                      </div>
                    </div>
                  </div>

                  <div className="gbx-scene gbx-scene-coin">
                    <div className="gbx-coin-wrap">
                      <span className="gbx-coin-halo"></span>
                      <span className="gbx-coin-shadow"></span>
                      <div className="gbx-coin">
                        <div className="gbx-face gbx-front">
                          <svg width="44" height="44" viewBox="0 0 32 32">
                            <path
                              fill="currentColor"
                              fillRule="evenodd"
                              d="M6 24.5V14a10 10 0 0 1 20 0v10.5Q23.5 20.4 21 24.5Q18.5 20.4 16 24.5Q13.5 20.4 11 24.5Q8.5 20.4 6 24.5Z M12.4 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z M19.6 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z"
                            />
                          </svg>
                          <b>GhostBackup</b>
                        </div>
                        <div className="gbx-face gbx-back">
                          <svg
                            width="36"
                            height="36"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.8"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="M12 3.2 19 6v5.4c0 4.2-2.7 7.7-7 9.4-4.3-1.7-7-5.2-7-9.4V6l7-2.8Z" />
                            <path d="m8.8 12 2.2 2.2 4.3-4.4" />
                          </svg>
                          <b>Protected</b>
                        </div>
                      </div>
                    </div>
                  </div>

                  <div className="gbx-scene gbx-scene-protect">
                    <div className="gbx-panel">
                      <span className="gbx-chip gbx-c1">
                        <i></i>AES-256 encrypted
                      </span>
                      <span className="gbx-chip gbx-c2 gbx-g">
                        <i></i>Ransomware guard
                      </span>
                      <span className="gbx-chip gbx-c3 gbx-b">
                        <i></i>Verified restore
                      </span>
                      <span className="gbx-chip gbx-c4">
                        <i></i>Snapshots
                      </span>
                      <div className="gbx-shield">
                        <span className="gbx-shield-halo"></span>
                        <span className="gbx-shield-halo gbx-two"></span>
                        <svg
                          width="42"
                          height="42"
                          viewBox="0 0 24 24"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="1.6"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                        >
                          <path d="M12 3.2 19 6v5.4c0 4.2-2.7 7.7-7 9.4-4.3-1.7-7-5.2-7-9.4V6l7-2.8Z" />
                          <path d="m8.8 12 2.2 2.2 4.3-4.4" />
                        </svg>
                        <span className="gbx-check">
                          <svg
                            width="11"
                            height="11"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="3"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="m5 12.5 4.5 4.5L19 7" />
                          </svg>
                        </span>
                      </div>
                    </div>
                  </div>

                  <div className="gbx-scene gbx-scene-cards">
                    <div className="gbx-restore">
                      <div className="gbx-restore-head">
                        <b>Version History</b>
                        <span>Restore any point</span>
                      </div>
                      <div className="gbx-restore-row">
                        <span className="gbx-ico">
                          <svg
                            width="13"
                            height="13"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.8"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3L4 9.2" />
                            <path d="M4 5.2v4h4" />
                            <path d="M12 8v4.4l2.8 1.7" />
                          </svg>
                        </span>
                        <span className="gbx-copy">
                          <b>Latest snapshot</b>
                          <span>Today · 09:41 · 39 files</span>
                        </span>
                        <span className="gbx-tag">Ready</span>
                        <span className="gbx-sweep"></span>
                      </div>
                      <div className="gbx-restore-row">
                        <span className="gbx-ico">
                          <svg
                            width="13"
                            height="13"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.8"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3L4 9.2" />
                            <path d="M4 5.2v4h4" />
                            <path d="M12 8v4.4l2.8 1.7" />
                          </svg>
                        </span>
                        <span className="gbx-copy">
                          <b>Earlier version</b>
                          <span>Yesterday · 18:20 · 38 files</span>
                        </span>
                        <span className="gbx-tag gbx-red">Version</span>
                      </div>
                      <div className="gbx-restore-row">
                        <span className="gbx-ico">
                          <svg
                            width="13"
                            height="13"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.8"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="M4 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7Z" />
                            <path d="M9 13h6" />
                          </svg>
                        </span>
                        <span className="gbx-copy">
                          <b>Invoice_03.txt</b>
                          <span>Deleted file · recovered from backup</span>
                        </span>
                        <span className="gbx-tag">Restored</span>
                      </div>
                    </div>
                  </div>

                  <div className="gbx-scene gbx-scene-grid">
                    <div className="gbx-detail">
                      <div className="gbx-detail-head">
                        <b>Backup overview</b>
                        <span>Every detail at a glance</span>
                      </div>
                      <div className="gbx-detail-grid">
                        <div className="gbx-dcard gbx-wide gbx-feature">
                          <span className="gbx-orb"></span>
                          <div className="gbx-dk gbx-g">
                            <i></i>Protection score
                          </div>
                          <div className="gbx-dv">100%</div>
                          <div className="gbx-dmeta">All checks passed · AES-256-GCM</div>
                          <div className="gbx-spark">
                            <i style={{ height: "30%" }}></i>
                            <i style={{ height: "46%" }}></i>
                            <i style={{ height: "40%" }}></i>
                            <i style={{ height: "62%" }}></i>
                            <i style={{ height: "58%" }}></i>
                            <i className="gbx-hi" style={{ height: "74%" }}></i>
                            <i className="gbx-hi" style={{ height: "82%" }}></i>
                            <i className="gbx-hi" style={{ height: "100%" }}></i>
                            <i className="gbx-hi" style={{ height: "90%" }}></i>
                          </div>
                        </div>
                        <div className="gbx-dcard">
                          <div className="gbx-dk">
                            <i></i>Files
                          </div>
                          <div className="gbx-dv">124</div>
                          <div className="gbx-dmeta">38 changed today</div>
                        </div>
                        <div className="gbx-dcard">
                          <div className="gbx-dk gbx-g">
                            <i></i>Snapshots
                          </div>
                          <div className="gbx-dv">6</div>
                          <div className="gbx-dmeta">Daily · 30 days</div>
                        </div>
                        <div className="gbx-dcard">
                          <div className="gbx-dk gbx-b">
                            <i></i>Storage
                          </div>
                          <div className="gbx-dv">
                            44<small>%</small>
                          </div>
                          <div className="gbx-bar">
                            <i></i>
                          </div>
                        </div>
                        <div className="gbx-dcard">
                          <div className="gbx-dk gbx-g">
                            <i></i>Last run
                          </div>
                          <div className="gbx-dv">
                            1 <small>file</small>
                          </div>
                          <div className="gbx-dmeta">37 B · Success</div>
                        </div>
                      </div>
                    </div>
                  </div>

                  <div className="gbx-caption gbx-cap1">Introducing GhostBackup</div>
                  <div className="gbx-caption gbx-cap2">Backups that protect themselves.</div>
                  <div className="gbx-caption gbx-cap3">Restore any file, any version.</div>
                  <div className="gbx-caption gbx-cap4">Every detail, at a glance.</div>
                </section>
              </div>
            </div>
          </div>
        </div>

        <div className="gbx-brand">
          <div className="gbx-name">
            GhostBackup<span className="gbx-stop"></span>
          </div>
          <div className="gbx-tag">Backup, recovery and protection</div>
        </div>
        <div className="gbx-boot">
          <div className="gbx-rail">
            <i></i>
          </div>
          <div className="gbx-status">
            <span className="gbx-pulse"></span>{" "}
            {crashed ? "Backup service stopped" : "Starting backup service"}
          </div>
        </div>
        {crashed && (
          <div className="gbx-splash-error" role="alert">
            <div>The backup service stopped unexpectedly (exit code: {crashCode}).</div>
            <div style={{ marginTop: 8 }}>
              Check that Python 3.10 or newer is installed, then run:
            </div>
            <code>pip install -r backend/requirements.txt</code>
          </div>
        )}
      </main>

      <footer className="gbx-foot">
        Private by design <em>·</em> Secure by default <em>·</em> Built for recovery
      </footer>
    </div>
  );
}
