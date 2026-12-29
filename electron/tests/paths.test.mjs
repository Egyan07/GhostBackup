import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import fs from "fs";
import os from "os";
import path from "path";
import { createRequire } from "module";

const require = createRequire(import.meta.url);
const { resolvePaths, pickPython, generateEnvFile, ensurePackagedData } = require("../paths.js");

describe("resolvePaths", () => {
  it("uses writable userData and resources for a packaged Windows build", () => {
    const rootDir = path.join("C:", "Program Files", "GhostBackup", "resources", "app.asar");
    const resourcesPath = path.join("C:", "Program Files", "GhostBackup", "resources");
    const userData = path.join("C:", "Users", "test", "AppData", "Roaming", "GhostBackup");
    const p = resolvePaths({ isPackaged: true, resourcesPath, rootDir, userData, isWin: true });

    expect(p.backendDir).toBe(path.join(resourcesPath, "backend"));
    expect(p.workDir).toBe(userData);
    expect(p.envFile).toBe(path.join(userData, ".env.local"));
    expect(p.configFile).toBe(path.join(userData, "config", "config.yaml"));
    expect(p.dbFile).toBe(path.join(userData, "ghostbackup.db"));
    expect(p.reportDir).toBe(path.join(userData, "reports"));
    expect(p.exampleConfig).toBe(path.join(resourcesPath, "config", "config.yaml.example"));
    expect(p.bundledPython).toBe(path.join(resourcesPath, "python", "python.exe"));
  });

  it("uses the bundled runtime and user data for a packaged macOS build", () => {
    const rootDir = "/Applications/GhostBackup.app/Contents/Resources/app.asar";
    const resourcesPath = "/Applications/GhostBackup.app/Contents/Resources";
    const userData = "/Users/test/Library/Application Support/GhostBackup";
    const p = resolvePaths({ isPackaged: true, resourcesPath, rootDir, userData, isWin: false });
    expect(p.backendDir).toBe(path.join(resourcesPath, "backend"));
    expect(p.configFile).toBe(path.join(userData, "config", "config.yaml"));
    expect(p.bundledPython).toBe(path.join(resourcesPath, "python", "bin", "python3"));
  });

  it("keeps the project layout in development", () => {
    const rootDir = path.join("C:", "repo");
    const p = resolvePaths({
      isPackaged: false,
      resourcesPath: "",
      rootDir,
      userData: "ignored",
      isWin: true,
    });

    expect(p.backendDir).toBe(path.join(rootDir, "backend"));
    expect(p.workDir).toBe(path.join(rootDir, "backend"));
    expect(p.envFile).toBe(path.join(rootDir, ".env.local"));
    expect(p.configFile).toBe(path.join(rootDir, "backend", "config", "config.yaml"));
    expect(p.dbFile).toBe(path.join(rootDir, "backend", "ghostbackup.db"));
    expect(p.bundledPython).toBe(path.join(rootDir, ".venv", "Scripts", "python.exe"));
  });
});

describe("pickPython", () => {
  it("uses bundled python when it exists", () => {
    const result = pickPython({
      isPackaged: true,
      isWin: true,
      bundledPython: "/res/python/python.exe",
      exists: () => true,
    });
    expect(result).toBe("/res/python/python.exe");
  });

  it("returns null in a packaged build when bundled python is missing", () => {
    const result = pickPython({
      isPackaged: true,
      isWin: true,
      bundledPython: "/res/python/python.exe",
      exists: () => false,
    });
    expect(result).toBeNull();
  });

  it("falls back to PATH python in development", () => {
    expect(
      pickPython({ isPackaged: false, isWin: true, bundledPython: "missing", exists: () => false })
    ).toBe("python");
    expect(
      pickPython({ isPackaged: false, isWin: false, bundledPython: "missing", exists: () => false })
    ).toBe("python3");
  });
});

describe("first-run data setup", () => {
  let tmpDir;

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "gb-paths-"));
    delete process.env.GHOSTBACKUP_ENCRYPTION_KEY;
  });

  afterEach(() => {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it("generates a Fernet key and HKDF salt in .env.local", () => {
    const envFile = path.join(tmpDir, ".env.local");
    expect(generateEnvFile(envFile)).toBe(true);
    const content = fs.readFileSync(envFile, "utf8");
    const key = content.match(/^GHOSTBACKUP_ENCRYPTION_KEY="(.+)"$/m)?.[1];
    const salt = content.match(/^GHOSTBACKUP_HKDF_SALT="(.+)"$/m)?.[1];
    expect(key).toMatch(/^[A-Za-z0-9_-]{43}=$/);
    expect(Buffer.from(key.replace(/-/g, "+").replace(/_/g, "/"), "base64")).toHaveLength(32);
    expect(salt).toMatch(/^[0-9a-f]{32}$/);
  });

  it("preserves an existing key and other env values", () => {
    const envFile = path.join(tmpDir, ".env.local");
    fs.writeFileSync(envFile, 'FOO=bar\nGHOSTBACKUP_ENCRYPTION_KEY="existing"\n');
    expect(generateEnvFile(envFile)).toBe(false);
    expect(fs.readFileSync(envFile, "utf8")).toBe(
      'FOO=bar\nGHOSTBACKUP_ENCRYPTION_KEY="existing"\n'
    );

    fs.writeFileSync(envFile, "FOO=bar\n");
    expect(generateEnvFile(envFile)).toBe(true);
    const content = fs.readFileSync(envFile, "utf8");
    expect(content).toContain("FOO=bar");
    expect(content).toContain("GHOSTBACKUP_ENCRYPTION_KEY=");
  });

  it("creates writable data folders and copies the example config", () => {
    const resourcesPath = path.join(tmpDir, "resources");
    const userData = path.join(tmpDir, "userData");
    fs.mkdirSync(path.join(resourcesPath, "config"), { recursive: true });
    fs.writeFileSync(path.join(resourcesPath, "config", "config.yaml.example"), "ssd_path: ''\n");

    const paths = resolvePaths({
      isPackaged: true,
      resourcesPath,
      rootDir: path.join(resourcesPath, "app.asar"),
      userData,
      isWin: true,
    });
    ensurePackagedData(paths);

    expect(fs.readFileSync(paths.configFile, "utf8")).toBe("ssd_path: ''\n");
    expect(fs.statSync(paths.reportDir).isDirectory()).toBe(true);
    expect(fs.readFileSync(paths.envFile, "utf8")).toContain("GHOSTBACKUP_ENCRYPTION_KEY=");
  });

  it("does not overwrite an existing config", () => {
    const resourcesPath = path.join(tmpDir, "resources");
    const userData = path.join(tmpDir, "userData");
    fs.mkdirSync(path.join(resourcesPath, "config"), { recursive: true });
    fs.writeFileSync(path.join(resourcesPath, "config", "config.yaml.example"), "ssd_path: ''\n");
    fs.mkdirSync(path.join(userData, "config"), { recursive: true });
    fs.writeFileSync(path.join(userData, "config", "config.yaml"), "ssd_path: 'D:\\\\Backup'\n");

    const paths = resolvePaths({
      isPackaged: true,
      resourcesPath,
      rootDir: path.join(resourcesPath, "app.asar"),
      userData,
      isWin: true,
    });
    ensurePackagedData(paths);
    expect(fs.readFileSync(paths.configFile, "utf8")).toBe("ssd_path: 'D:\\\\Backup'\n");
  });
});
