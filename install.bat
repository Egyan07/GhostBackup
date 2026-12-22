@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo  ============================================
echo   GhostBackup Setup
echo  ============================================
echo.

REM ── Python check ──────────────────────────────────────────────────────────
python --version >nul 2>&1
if errorlevel 1 (
    echo  [ERROR] Python not found.
    echo  Download Python 3.10 or newer from https://python.org
    echo  Make sure to tick "Add Python to PATH" during installation.
    pause & exit /b 1
)

for /f "tokens=2" %%v in ('python --version 2^>^&1') do set PYVER=%%v
for /f "tokens=1 delims=." %%a in ("!PYVER!") do set PYMAJ=%%a
for /f "tokens=2 delims=." %%b in ("!PYVER!") do set PYMIN=%%b

if !PYMAJ! LSS 3 goto :py_old
if !PYMAJ! EQU 3 if !PYMIN! LSS 10 goto :py_old
echo  [OK] Python !PYVER!
goto :py_ok

:py_old
echo  [ERROR] Python 3.10 or newer required ^(found !PYVER!^).
echo  Download from https://python.org
pause & exit /b 1

:py_ok

REM ── Node.js check ─────────────────────────────────────────────────────────
node --version >nul 2>&1
if errorlevel 1 (
    echo  [ERROR] Node.js not found.
    echo  Download Node.js 22 or newer from https://nodejs.org
    pause & exit /b 1
)

for /f "tokens=* delims=v" %%v in ('node --version') do set NODEVER=%%v
for /f "tokens=1 delims=." %%a in ("!NODEVER!") do set NODEMAJ=%%a
if !NODEMAJ! LSS 22 (
    echo  [ERROR] Node.js 22 or newer required ^(found v!NODEVER!^).
    echo  Download from https://nodejs.org
    pause & exit /b 1
)
echo  [OK] Node.js v!NODEVER!
echo.

REM ── Step 1: Python virtual environment ────────────────────────────────────
echo  [1/5] Creating Python virtual environment...
python -m venv .venv
if errorlevel 1 (
    echo  [ERROR] Failed to create virtual environment.
    pause & exit /b 1
)

REM ── Step 2: Python packages ────────────────────────────────────────────────
echo  [2/5] Installing Python packages ^(this may take a minute^)...
call .venv\Scripts\activate.bat
pip install -r backend\requirements.txt -q
if errorlevel 1 (
    echo  [ERROR] pip install failed. Check your internet connection and try again.
    pause & exit /b 1
)

REM ── Step 3: Node packages ─────────────────────────────────────────────────
echo  [3/5] Installing Node packages...
call npm install --legacy-peer-deps --silent
if errorlevel 1 (
    echo  [ERROR] npm install failed. Check your internet connection and try again.
    pause & exit /b 1
)

REM ── Step 4: Rust helpers (VSS + imaging + recovery tool + storage) ───────
echo  [4/5] Building Rust helpers ^(VSS service + imaging helper + recovery tool + storage engine^)...
cargo --version >nul 2>&1
if errorlevel 1 (
    echo  [WARN] Rust not found. VSS snapshots and dedup/compression will be off.
    echo         Install Rust: https://rustup.rs
) else (
    cargo build --release --manifest-path vss-service\Cargo.toml
    if errorlevel 1 (
        echo  [WARN] VSS service build failed. Locked files will use the retry fallback.
    ) else (
        echo  Installing VSS service ^(Windows will ask for administrator rights^)...
        powershell -NoProfile -ExecutionPolicy Bypass -File "vss-service\install-vss-service.ps1" -ExePath "vss-service\target\release\ghostbackup-vss.exe"
    )
    cargo build --release --manifest-path imaging-helper\Cargo.toml
    if errorlevel 1 (
        echo  [WARN] Imaging helper build failed. Full disk images will be unavailable.
    )
    cargo build --release --manifest-path recovery-tool\Cargo.toml
    if errorlevel 1 (
        echo  [WARN] Recovery tool build failed. Recovery media builds will be unavailable.
    )
    python scripts\build_storage.py
    if errorlevel 1 (
        echo  [WARN] Storage engine build failed. Backups will use whole-file copies.
    )
)

REM ── Step 5: Configure paths and generate encryption key ───────────────────
echo  [5/5] Configuring GhostBackup...
echo.
python backend\setup_helper.py
if errorlevel 1 (
    echo  [ERROR] Configuration failed. See the error above.
    pause & exit /b 1
)

REM ── Create start.bat ──────────────────────────────────────────────────────
if exist start.bat (
    echo  [SKIP] start.bat already exists — not overwriting.
) else (
    (
        echo @echo off
        echo call .venv\Scripts\activate.bat
        echo npm run dev
    ) > start.bat
)

echo.
echo  ============================================
echo   Installation complete!
echo  ============================================
echo.
echo   Double-click start.bat to launch GhostBackup.
echo.
pause
