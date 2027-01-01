/**
 * main.js — GhostBackup Electron Main Process
 *
 * Spawns the Python backend, manages the application window and system tray,
 * handles IPC with the renderer, and forwards desktop notifications from
 * the backend's HTTP notification server.
 */

const {
  app,
  BrowserWindow,
  ipcMain,
  dialog,
  shell,
  Tray,
  Menu,
  nativeImage,
  nativeTheme,
  Notification,
} = require("electron");
const path = require("path");
const fs = require("fs");
const http = require("http");
const crypto = require("crypto");
const { spawn, execSync, execFileSync } = require("child_process");
const { resolvePaths, pickPython, ensurePackagedData, restrictWindowsAcl } = require("./paths");

// ── Constants ─────────────────────────────────────────────────────────────────
const API_PORT = Number(process.env.GHOSTBACKUP_API_PORT || 8765);
const API_URL = `http://127.0.0.1:${API_PORT}`;
const API_HEALTH_URL = `${API_URL}/health`;
const HEALTH_TIMEOUT = 30000;
const IS_DEV = process.argv.includes("--dev") || process.env.NODE_ENV === "development";
const IS_WIN = process.platform === "win32";
const IS_MAC = process.platform === "darwin";
const IS_PACKAGED = app.isPackaged === true;

if (process.env.GHOSTBACKUP_USER_DATA_DIR) {
  const userDataDir = path.resolve(process.env.GHOSTBACKUP_USER_DATA_DIR);
  fs.mkdirSync(userDataDir, { recursive: true });
  app.setPath("userData", userDataDir);
}

const ROOT_DIR = path.join(__dirname, "..");
const PATHS = resolvePaths({
  isPackaged: IS_PACKAGED,
  resourcesPath: process.resourcesPath,
  rootDir: ROOT_DIR,
  userData: app.getPath("userData"),
  isWin: IS_WIN,
});
const BACKEND_DIR = PATHS.backendDir;
const ICON_PATH = path.join(ROOT_DIR, "assets", "icon.png");
const ENV_FILE = PATHS.envFile;

const LAUNCHED_AT_STARTUP = process.argv.includes("--startup-minimized");

// Generate a fresh API token on every launch. Passed to the Python backend
// via GHOSTBACKUP_API_TOKEN and required in every request as X-API-Key.
const API_TOKEN = crypto.randomBytes(32).toString("hex");

// ── State ─────────────────────────────────────────────────────────────────────
let mainWindow = null;
let tray = null;
let pythonProcess = null;
let backendReady = false;

// ── Single instance lock ──────────────────────────────────────────────────────
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
  process.exit(0);
}

app.on("second-instance", () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  }
});

// ── Windows Startup Registration ──────────────────────────────────────────────
const STARTUP_RUN_KEY = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run";
const STARTUP_SETTINGS_KEY = "HKCU\\Software\\GhostBackup";

function startupDisabledByUser() {
  try {
    const output = execFileSync("reg", ["query", STARTUP_SETTINGS_KEY, "/v", "StartupEnabled"], {
      encoding: "utf8",
      windowsHide: true,
    });
    return /REG_SZ\s+0\s*$/m.test(output);
  } catch {
    return false;
  }
}

function setStartupPreference(enabled) {
  try {
    execFileSync(
      "reg",
      [
        "add",
        STARTUP_SETTINGS_KEY,
        "/v",
        "StartupEnabled",
        "/t",
        "REG_SZ",
        "/d",
        enabled ? "1" : "0",
        "/f",
      ],
      { encoding: "utf8", windowsHide: true }
    );
  } catch (err) {
    console.warn("[startup] Could not save startup preference:", err.message);
  }
}

function registerWindowsStartup() {
  if (!IS_WIN || IS_DEV) return;
  try {
    setStartupPreference(true);
    const exePath = process.execPath;
    const regValue = `"${exePath}" --startup-minimized`;
    try {
      const current = execFileSync("reg", ["query", STARTUP_RUN_KEY, "/v", "GhostBackup"], {
        encoding: "utf8",
        windowsHide: true,
      });
      if (current.includes(exePath)) return; // already registered
    } catch {
      // Key doesn't exist yet — fall through to add it
    }
    execFileSync(
      "reg",
      ["add", STARTUP_RUN_KEY, "/v", "GhostBackup", "/t", "REG_SZ", "/d", regValue, "/f"],
      { encoding: "utf8", windowsHide: true }
    );
    console.log("[startup] Registered in Windows startup");
  } catch (err) {
    console.warn("[startup] Could not register Windows startup entry:", err.message);
  }
}

function unregisterWindowsStartup() {
  if (!IS_WIN) return;
  setStartupPreference(false);
  try {
    execFileSync("reg", ["delete", STARTUP_RUN_KEY, "/v", "GhostBackup", "/f"], {
      encoding: "utf8",
      windowsHide: true,
    });
    console.log("[startup] Removed from Windows startup");
  } catch (err) {
    console.warn("[startup] Could not remove Windows startup entry:", err.message);
  }
}

function isRegisteredInStartup() {
  if (IS_DEV) return false;
  if (IS_MAC) {
    try {
      return app.getLoginItemSettings().openAtLogin === true;
    } catch {
      return false;
    }
  }
  if (!IS_WIN) return false;
  try {
    const result = execFileSync("reg", ["query", STARTUP_RUN_KEY, "/v", "GhostBackup"], {
      encoding: "utf8",
      windowsHide: true,
    });
    return result.includes("GhostBackup");
  } catch {
    return false;
  }
}

function toggleMacStartup() {
  if (!IS_MAC) return false;
  const enable = !isRegisteredInStartup();
  try {
    app.setLoginItemSettings({ openAtLogin: enable, args: ["--startup-minimized"] });
  } catch (err) {
    console.warn("[startup] Could not update macOS login item:", err.message);
    return false;
  }
  new Notification({
    title: "GhostBackup",
    body: enable ? "Will now start automatically at login" : "Removed from login startup",
  }).show();
  return true;
}

// ── Port Conflict Resolution ──────────────────────────────────────────────────
/**
 * Only terminate a process occupying our API port if it is identifiably
 * a Python or previous GhostBackup process. Never blindly kill unknown processes.
 */
function killPortConflict(port) {
  if (!IS_WIN) {
    try {
      const result = execSync(`lsof -ti:${port}`, { encoding: "utf8" }).trim();
      if (!result) return;
      result.split("\n").forEach((pid) => {
        pid = pid.trim();
        if (!pid) return;
        try {
          const cmdline = execSync(`ps -p ${pid} -o comm=`, { encoding: "utf8" })
            .trim()
            .toLowerCase();
          if (cmdline.includes("python") || cmdline.includes("ghostbackup")) {
            execSync(`kill -9 ${pid}`);
            console.log(`[main] Killed python/ghostbackup PID ${pid} on port ${port}`);
          } else {
            console.warn(
              `[main] Port ${port} held by '${cmdline}' (PID ${pid}) — NOT killing unknown process`
            );
          }
        } catch {
          // Cannot determine process name — skip to be safe
        }
      });
    } catch {
      // No process on this port
    }
    return;
  }

  // Windows
  try {
    const output = execSync("netstat -ano", { encoding: "utf8", windowsHide: true });
    const killed = new Set();

    for (const line of output.split("\n")) {
      if (!line.includes(`:${port}`) || !line.includes("LISTENING")) continue;
      const parts = line.trim().split(/\s+/);
      const pid = parts[parts.length - 1];
      if (!pid || pid === "0" || killed.has(pid)) continue;

      try {
        const info = execSync(`tasklist /FI "PID eq ${pid}" /FO CSV /NH`, {
          encoding: "utf8",
          windowsHide: true,
        }).toLowerCase();

        if (info.includes("python") || info.includes("ghostbackup")) {
          killed.add(pid);
          execSync(`taskkill /PID ${pid} /F`, { windowsHide: true });
          console.log(`[main] Killed python PID ${pid} on port ${port}`);
        } else {
          console.warn(`[main] Port ${port} held by non-python PID ${pid} — skipping kill`);
        }
      } catch {
        console.warn(`[main] Could not check PID ${pid} — skipping`);
      }
    }
  } catch (err) {
    console.warn("[main] Port conflict check failed:", err.message);
  }
}

/** Non-blocking async sleep using setTimeout. */
function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ── Notification Server (port 8766) ──────────────────────────────────────────
function startNotifyServer() {
  const notifyServer = http.createServer((req, res) => {
    if (req.method !== "POST" || req.url !== "/notify") {
      res.writeHead(404);
      res.end();
      return;
    }

    // Validate API token — only the backend should send notifications
    const token = req.headers["x-api-key"];
    if (token !== API_TOKEN) {
      res.writeHead(401);
      res.end("Unauthorized");
      return;
    }

    let body = "";
    let bodySize = 0;
    req.on("data", (chunk) => {
      bodySize += chunk.length;
      if (bodySize > 10240) {
        req.destroy();
        return;
      }
      body += chunk;
    });
    req.on("end", () => {
      try {
        const { title, body: msg } = JSON.parse(body);
        if (title && Notification.isSupported()) {
          new Notification({ title, body: msg || "" }).show();
          mainWindow?.webContents.send("alert:new", { title, body: msg });
        }
      } catch {
        // Ignore malformed payloads
      }
      res.writeHead(200);
      res.end("ok");
    });
  });

  killPortConflict(8766);
  notifyServer.listen(8766, "127.0.0.1", () => {
    console.log("[main] Notify server listening on 127.0.0.1:8766");
  });

  notifyServer.on("error", (err) => {
    console.warn("[main] Notify server error:", err.message);
  });
}

function loadEnvFile() {
  if (!fs.existsSync(ENV_FILE)) return;
  const lines = fs.readFileSync(ENV_FILE, "utf8").split("\n");
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const idx = trimmed.indexOf("=");
    if (idx === -1) continue;
    const key = trimmed.slice(0, idx).trim();
    const val = trimmed
      .slice(idx + 1)
      .trim()
      .replace(/^["']|["']$/g, "");
    if (!process.env[key]) process.env[key] = val;
  }
  console.log(`[main] Loaded env from ${ENV_FILE}`);
}

// ── Python backend spawning ───────────────────────────────────────────────────
function getPythonExecutable() {
  return pickPython({
    isPackaged: IS_PACKAGED,
    isWin: IS_WIN,
    bundledPython: PATHS.bundledPython,
    exists: (p) => fs.existsSync(p),
  });
}

function spawnPythonBackend() {
  const python = getPythonExecutable();
  const script = path.join(BACKEND_DIR, "api.py");

  if (!python) {
    console.error(`[main] Bundled Python runtime not found: ${PATHS.bundledPython}`);
    showFatalError(
      "Backend runtime missing",
      `The bundled Python runtime was not found at:\n${PATHS.bundledPython}\n\nReinstall GhostBackup.`
    );
    return null;
  }

  if (!fs.existsSync(script)) {
    console.error(`[main] Backend script not found: ${script}`);
    showFatalError("Backend not found", `api.py not found at:\n${script}`);
    return null;
  }

  console.log(`[main] Starting Python backend: ${python} ${script}`);

  const proc = spawn(python, [script], {
    cwd: PATHS.workDir,
    env: {
      ...process.env,
      PYTHONUNBUFFERED: "1",
      PYTHONNOUSERSITE: "1",
      GHOSTBACKUP_API_PORT: String(API_PORT),
      GHOSTBACKUP_API_TOKEN: API_TOKEN,
      GHOSTBACKUP_CONFIG: process.env.GHOSTBACKUP_CONFIG || PATHS.configFile,
      GHOSTBACKUP_DB_PATH: process.env.GHOSTBACKUP_DB_PATH || PATHS.dbFile,
      GHOSTBACKUP_REPORT_DIR: process.env.GHOSTBACKUP_REPORT_DIR || PATHS.reportDir,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });

  proc.stdout.on("data", (data) => {
    data
      .toString()
      .trim()
      .split("\n")
      .forEach((l) => console.log(`[python] ${l}`));
  });
  proc.stderr.on("data", (data) => {
    data
      .toString()
      .trim()
      .split("\n")
      .forEach((l) => console.error(`[python:err] ${l}`));
  });
  proc.on("exit", (code, signal) => {
    console.log(`[main] Python backend exited — code: ${code}, signal: ${signal}`);
    backendReady = false;
    if (!app.isQuitting) showBackendCrashNotification(code);
  });
  proc.on("error", (err) => {
    console.error(`[main] Failed to spawn Python: ${err.message}`);
    showFatalError(
      "Backend failed to start",
      `Could not start the backend.\n\nError: ${err.message}\n\n` +
        (IS_PACKAGED
          ? "Reinstall GhostBackup and try again."
          : "Make sure Python 3.10+ is installed and run pip install -r backend/requirements.txt.")
    );
  });

  return proc;
}

// ── Backend health check ──────────────────────────────────────────────────────
function waitForBackend(timeoutMs = HEALTH_TIMEOUT) {
  return new Promise((resolve, reject) => {
    const start = Date.now();
    let attempts = 0;
    let settled = false;
    const delays = [200, 300, 500, 800, 1000, 1500, 2000];

    const finish = (fn, value) => {
      if (settled) return;
      settled = true;
      fn(value);
    };

    const poll = () => {
      if (settled) return;
      attempts++;
      const req = http.get(API_HEALTH_URL, (res) => {
        if (res.statusCode === 200) {
          console.log(`[main] Backend ready after ${attempts} polls (${Date.now() - start}ms)`);
          backendReady = true;
          finish(resolve);
        } else {
          scheduleRetry();
        }
      });
      req.on("error", () => scheduleRetry());
      req.setTimeout(400, () => {
        req.destroy();
        scheduleRetry();
      });
    };

    const scheduleRetry = () => {
      if (settled) return;
      if (Date.now() - start > timeoutMs) {
        finish(reject, new Error(`Backend did not become ready within ${timeoutMs}ms`));
        return;
      }
      const delay = delays[Math.min(attempts, delays.length - 1)];
      setTimeout(poll, delay);
    };

    poll();
  });
}

// ── Window creation ───────────────────────────────────────────────────────────
function createWindow() {
  // Keep the native title bar light to match the app paper theme.
  nativeTheme.themeSource = "light";
  if (IS_WIN || process.platform === "linux") Menu.setApplicationMenu(null);

  mainWindow = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 960,
    minHeight: 600,
    backgroundColor: "#e7e9e3",
    titleBarStyle: IS_MAC ? "hiddenInset" : "default",
    autoHideMenuBar: true,
    icon: fs.existsSync(ICON_PATH) ? ICON_PATH : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
    show: false,
  });

  if (IS_DEV) {
    // In dev mode, override CSP to allow Vite HMR (inline styles, websocket)
    mainWindow.webContents.session.webRequest.onHeadersReceived((details, callback) => {
      callback({
        responseHeaders: {
          ...details.responseHeaders,
          "Content-Security-Policy": [
            "default-src 'self'; " +
              "script-src 'self' 'unsafe-inline'; " +
              "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; " +
              "font-src 'self' https://fonts.gstatic.com; " +
              `connect-src 'self' ${API_URL} ws://localhost:3000 ws://127.0.0.1:3000; ` +
              "img-src 'self' data:;",
          ],
        },
      });
    });
    mainWindow.loadURL("http://localhost:3000");
    mainWindow.webContents.openDevTools({ mode: "detach" });
  } else {
    mainWindow.webContents.session.webRequest.onHeadersReceived((details, callback) => {
      callback({
        responseHeaders: {
          ...details.responseHeaders,
          "Content-Security-Policy": [
            "default-src 'self'; " +
              "script-src 'self'; " +
              "style-src 'self' 'unsafe-inline'; " +
              "img-src 'self' data:; " +
              "font-src 'self'; " +
              `connect-src 'self' http://localhost:${API_PORT} http://127.0.0.1:${API_PORT}; ` +
              "object-src 'none'; " +
              "base-uri 'self'; " +
              "form-action 'self'; " +
              "frame-ancestors 'none';",
          ],
        },
      });
    });
    mainWindow.loadFile(path.join(ROOT_DIR, "dist", "index.html"));
  }

  mainWindow.once("ready-to-show", () => {
    if (!LAUNCHED_AT_STARTUP) mainWindow.show();
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith("http")) shell.openExternal(url);
    return { action: "deny" };
  });

  mainWindow.on("close", (e) => {
    if (!app.isQuitting && tray) {
      e.preventDefault();
      mainWindow.hide();
    }
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });
}

function createTray() {
  const icon = fs.existsSync(ICON_PATH)
    ? nativeImage.createFromPath(ICON_PATH).resize({ width: 16, height: 16 })
    : nativeImage.createEmpty();

  try {
    tray = new Tray(icon);
    tray.setToolTip("GhostBackup");
  } catch (err) {
    console.warn("[tray] Tray icon unavailable:", err.message);
    tray = null;
    return;
  }

  const rebuildMenu = () => {
    const startupEnabled = isRegisteredInStartup();
    const menu = Menu.buildFromTemplate([
      {
        label: "Open GhostBackup",
        click: () => {
          mainWindow?.show();
          mainWindow?.focus();
        },
      },
      { type: "separator" },
      {
        label: "Run Backup Now",
        click: async () => {
          try {
            await fetch(`${API_URL}/run/start`, {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "X-API-Key": API_TOKEN,
              },
              body: JSON.stringify({ full: false }),
            });
            new Notification({ title: "GhostBackup", body: "Backup started" }).show();
          } catch (e) {
            console.error("[tray] Run start failed:", e.message);
          }
        },
      },
      { type: "separator" },
      ...(IS_WIN
        ? [
            {
              label: startupEnabled ? "Start with Windows (enabled)" : "Start with Windows",
              click: () => {
                if (isRegisteredInStartup()) {
                  unregisterWindowsStartup();
                  new Notification({
                    title: "GhostBackup",
                    body: "Removed from Windows startup",
                  }).show();
                } else {
                  registerWindowsStartup();
                  new Notification({
                    title: "GhostBackup",
                    body: "Will now start automatically with Windows",
                  }).show();
                }
                rebuildMenu();
              },
            },
          ]
        : []),
      ...(IS_MAC
        ? [
            {
              label: startupEnabled ? "Start at Login (enabled)" : "Start at Login",
              click: () => {
                toggleMacStartup();
                rebuildMenu();
              },
            },
          ]
        : []),
      { type: "separator" },
      {
        label: "Quit GhostBackup",
        click: () => {
          app.isQuitting = true;
          app.quit();
        },
      },
    ]);
    tray.setContextMenu(menu);
  };

  rebuildMenu();
  tray.on("double-click", () => {
    mainWindow?.show();
    mainWindow?.focus();
  });
}

// ── IPC handlers ──────────────────────────────────────────────────────────────
function registerIpcHandlers() {
  ipcMain.handle("dialog:open-directory", async () => {
    const result = await dialog.showOpenDialog(mainWindow, {
      properties: ["openDirectory", "createDirectory"],
      title: "Select Restore Destination",
    });
    return result.canceled ? null : result.filePaths[0];
  });

  ipcMain.handle("dialog:open-file", async (_, filters) => {
    const result = await dialog.showOpenDialog(mainWindow, {
      properties: ["openFile"],
      filters: filters || [{ name: "YAML", extensions: ["yaml", "yml"] }],
    });
    return result.canceled ? null : result.filePaths[0];
  });

  ipcMain.handle("credentials:save", async (_, { key, value }) => {
    const ALLOWED_KEYS = [
      "GHOSTBACKUP_SMTP_PASSWORD",
      "GHOSTBACKUP_ENCRYPTION_KEY",
      "GHOSTBACKUP_HKDF_SALT",
    ];
    if (!ALLOWED_KEYS.includes(key)) {
      return { success: false, error: "Unknown credential key" };
    }
    const safeValue = value.replace(/[\r\n"\\]/g, "");
    if (safeValue !== value) {
      return { success: false, error: "Invalid characters in credential value" };
    }
    try {
      process.env[key] = safeValue;
      fs.mkdirSync(path.dirname(ENV_FILE), { recursive: true });
      let envContent = fs.existsSync(ENV_FILE) ? fs.readFileSync(ENV_FILE, "utf8") : "";
      const regex = new RegExp(`^${key}=.*$`, "m");
      if (regex.test(envContent)) {
        envContent = envContent.replace(regex, `${key}="${safeValue}"`);
      } else {
        envContent += `\n${key}="${safeValue}"`;
      }
      fs.writeFileSync(ENV_FILE, envContent.trim() + "\n", { mode: 0o600 });
      restrictWindowsAcl(ENV_FILE);
      return { success: true };
    } catch (err) {
      return { success: false, error: err.message };
    }
  });

  ipcMain.handle("credentials:status", async () => ({
    smtp_password: !!process.env.GHOSTBACKUP_SMTP_PASSWORD,
    encryption_key: !!process.env.GHOSTBACKUP_ENCRYPTION_KEY,
    hkdf_salt: !!process.env.GHOSTBACKUP_HKDF_SALT,
  }));

  ipcMain.handle("credentials:encryption-key", async () => {
    let key = "";
    try {
      if (fs.existsSync(ENV_FILE)) {
        const content = fs.readFileSync(ENV_FILE, "utf8");
        const match = content.match(/^\s*GHOSTBACKUP_ENCRYPTION_KEY\s*=\s*"?([^"\r\n]+)"?\s*$/m);
        key = match ? match[1].trim() : "";
      }
    } catch {
      key = "";
    }
    if (!key) key = process.env.GHOSTBACKUP_ENCRYPTION_KEY || "";
    return { key: key || null, envFile: ENV_FILE, packaged: IS_PACKAGED };
  });

  ipcMain.handle("shell:open-path", async (_, filePath) => {
    if (!filePath) return;
    const resolved = path.resolve(filePath);
    try {
      const stat = fs.statSync(resolved);
      if (!stat.isDirectory()) return { error: "Not a directory" };
    } catch {
      return { error: "Path not found" };
    }
    await shell.openPath(resolved);
  });

  ipcMain.handle("app:api-url", async () => API_URL);
  ipcMain.handle("app:version", async () => app.getVersion());
  ipcMain.handle("app:author", async () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(ROOT_DIR, "package.json"), "utf8"));
    const author = pkg.author;
    // package.json keeps {name, email} for the Linux .deb metadata; the UI needs text.
    return typeof author === "string" ? author : author?.name || "";
  });
  ipcMain.handle("app:api-token", async () => API_TOKEN);

  ipcMain.handle("backend:status", async () => ({
    ready: backendReady,
    url: API_URL,
    pid: pythonProcess?.pid ?? null,
  }));

  ipcMain.handle("notify", async (_, { title, body }) => {
    new Notification({ title, body }).show();
  });

  ipcMain.handle("startup:get", async () => isRegisteredInStartup());

  ipcMain.handle("startup:set", async (_, enable) => {
    try {
      if (enable) registerWindowsStartup();
      else unregisterWindowsStartup();
      return { success: true, enabled: isRegisteredInStartup() };
    } catch (err) {
      return { success: false, error: err.message };
    }
  });

  ipcMain.handle("report:save-pdf", async (_, { html, defaultName } = {}) => {
    if (typeof html !== "string" || !html) return { error: "No report content" };
    const result = await dialog.showSaveDialog(mainWindow, {
      title: "Save Health Report",
      defaultPath: path.join(
        app.getPath("downloads"),
        defaultName || "GhostBackup-Health-Report.pdf"
      ),
      filters: [{ name: "PDF", extensions: ["pdf"] }],
    });
    if (result.canceled || !result.filePath) return null;
    const htmlPath = path.join(app.getPath("temp"), `ghostbackup-report-${Date.now()}.html`);
    const pdfWindow = new BrowserWindow({
      show: false,
      webPreferences: { sandbox: true, javascript: false },
    });
    try {
      fs.writeFileSync(htmlPath, html, "utf8");
      await pdfWindow.loadFile(htmlPath);
      const pdf = await pdfWindow.webContents.printToPDF({
        printBackground: true,
        pageSize: "A4",
      });
      fs.writeFileSync(result.filePath, pdf);
      return { path: result.filePath };
    } catch (err) {
      return { error: err.message };
    } finally {
      pdfWindow.destroy();
      fs.rmSync(htmlPath, { force: true });
    }
  });
}

// ── Error helpers ─────────────────────────────────────────────────────────────
function showFatalError(title, message) {
  dialog.showErrorBox(`GhostBackup — ${title}`, message);
}

function showBackendCrashNotification(exitCode) {
  if (Notification.isSupported()) {
    new Notification({
      title: "GhostBackup — Backend Error",
      body: `The backup service stopped unexpectedly (code ${exitCode}). Restart the app.`,
    }).show();
  }
  mainWindow?.webContents.send("backend:crashed", { exitCode });
}

// ── App lifecycle ─────────────────────────────────────────────────────────────
app.whenReady().then(async () => {
  console.log("[main] App ready — starting GhostBackup");

  if (IS_PACKAGED) {
    fs.mkdirSync(PATHS.dataDir, { recursive: true });
    ensurePackagedData(PATHS);
  }
  loadEnvFile();
  registerIpcHandlers();
  startNotifyServer();

  console.log(`[main] Checking port ${API_PORT} for conflicts...`);
  killPortConflict(API_PORT);

  createWindow();
  if (!IS_DEV && !IS_MAC && !startupDisabledByUser()) {
    registerWindowsStartup();
  }

  pythonProcess = spawnPythonBackend();
  if (!pythonProcess) return;

  try {
    await waitForBackend(HEALTH_TIMEOUT);
    console.log("[main] Backend healthy — renderer ready");
    mainWindow?.webContents.send("backend:ready", { url: API_URL });
  } catch (err) {
    console.error("[main] Backend failed to start:", err.message);
    showFatalError(
      "Backend Startup Failed",
      `GhostBackup's Python backend did not start within 30 seconds.\n\n${err.message}\n\n` +
        (IS_PACKAGED
          ? "Reinstall GhostBackup and try again."
          : "Check that Python 3.10+ is installed and run:\npip install -r backend/requirements.txt")
    );
    app.quit();
    return;
  }

  createTray();

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
    else mainWindow?.show();
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    if (!tray) app.quit();
  }
});

app.on("before-quit", () => {
  app.isQuitting = true;
});

app.on("quit", () => {
  console.log("[main] App quitting — killing Python backend...");
  if (pythonProcess && !pythonProcess.killed) {
    pythonProcess.kill("SIGTERM");
    // Give it 1s to exit gracefully, then force-kill and clean up the port
    setTimeout(() => {
      if (pythonProcess && !pythonProcess.killed) {
        pythonProcess.kill("SIGKILL");
      }
      // Final safety net: kill anything still holding the port
      killPortConflict(API_PORT);
    }, 1000);
  } else {
    // Process already gone — still clean up port just in case
    killPortConflict(API_PORT);
  }
  tray?.destroy();
});

process.on("uncaughtException", (err) => {
  console.error("[main] Uncaught exception:", err);
  dialog.showErrorBox("GhostBackup Error", err.message);
});
