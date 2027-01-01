const { execFileSync } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");

function restrictWindowsAcl(file) {
  if (process.platform !== "win32") return;
  const account = process.env.USERNAME || os.userInfo().username;
  const user = process.env.USERDOMAIN ? `${process.env.USERDOMAIN}\\${account}` : account;
  try {
    execFileSync("icacls", [file, "/inheritance:r", "/grant:r", `${user}:F`], {
      stdio: "ignore",
    });
  } catch (err) {
    console.warn(`[paths] Could not restrict permissions on ${file}: ${err.message}`);
  }
}

function resolvePaths({ isPackaged, resourcesPath, rootDir, userData, isWin }) {
  const resourceRoot = isPackaged ? resourcesPath : rootDir;
  const backendDir = isPackaged
    ? path.join(resourcesPath, "backend")
    : path.join(rootDir, "backend");
  const dataDir = isPackaged ? userData : rootDir;
  const pythonRoot = isPackaged ? path.join(resourcesPath, "python") : path.join(rootDir, ".venv");

  return {
    backendDir,
    dataDir,
    workDir: isPackaged ? dataDir : backendDir,
    envFile: path.join(dataDir, ".env.local"),
    configFile: isPackaged
      ? path.join(dataDir, "config", "config.yaml")
      : path.join(backendDir, "config", "config.yaml"),
    dbFile: isPackaged
      ? path.join(dataDir, "ghostbackup.db")
      : path.join(backendDir, "ghostbackup.db"),
    reportDir: isPackaged ? path.join(dataDir, "reports") : path.join(backendDir, "reports"),
    exampleConfig: path.join(
      resourceRoot,
      isPackaged
        ? path.join("config", "config.yaml.example")
        : path.join("backend", "config", "config.yaml.example")
    ),
    bundledPython: isWin
      ? path.join(pythonRoot, isPackaged ? "python.exe" : path.join("Scripts", "python.exe"))
      : path.join(
          pythonRoot,
          isPackaged ? path.join("bin", "python3") : path.join("bin", "python3")
        ),
  };
}

function pickPython({ isPackaged, isWin, bundledPython, exists }) {
  if (exists(bundledPython)) return bundledPython;
  if (isPackaged) return null;
  return isWin ? "python" : "python3";
}

function generateEnvFile(envFile) {
  let existing = "";
  if (fs.existsSync(envFile)) {
    existing = fs.readFileSync(envFile, "utf8").trim();
    if (/^GHOSTBACKUP_ENCRYPTION_KEY=.+/m.test(existing)) return false;
  }

  const key = crypto.randomBytes(32).toString("base64").replace(/\+/g, "-").replace(/\//g, "_");
  const salt = crypto.randomBytes(16).toString("hex");

  const lines = existing ? [existing] : [];
  lines.push(`GHOSTBACKUP_ENCRYPTION_KEY="${key}"`, `GHOSTBACKUP_HKDF_SALT="${salt}"`);
  fs.mkdirSync(path.dirname(envFile), { recursive: true });
  fs.writeFileSync(envFile, lines.join("\n") + "\n", { mode: 0o600 });
  restrictWindowsAcl(envFile);
  return true;
}

function ensurePackagedData(paths) {
  fs.mkdirSync(path.dirname(paths.configFile), { recursive: true });
  fs.mkdirSync(paths.reportDir, { recursive: true });
  if (!fs.existsSync(paths.configFile) && fs.existsSync(paths.exampleConfig)) {
    fs.copyFileSync(paths.exampleConfig, paths.configFile);
  }
  if (!process.env.GHOSTBACKUP_ENCRYPTION_KEY) {
    generateEnvFile(paths.envFile);
  }
}

module.exports = {
  resolvePaths,
  pickPython,
  generateEnvFile,
  ensurePackagedData,
  restrictWindowsAcl,
};
