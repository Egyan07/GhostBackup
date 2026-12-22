use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::protocol::{valid_id, valid_volume, Snapshot};
use crate::state::snapshots_dir;

const CREATE_SCRIPT: &str = r#"
$ErrorActionPreference = 'Stop'
$result = Invoke-CimMethod -ClassName Win32_ShadowCopy -MethodName Create -Arguments @{ Volume = '__VOLUME__'; Context = 'ClientAccessible' }
if ($result.ReturnValue -ne 0) { throw "Win32_ShadowCopy.Create failed with code $($result.ReturnValue)" }
$shadow = Get-CimInstance Win32_ShadowCopy | Where-Object { $_.ID -eq $result.ShadowID } | Select-Object -First 1
if (-not $shadow) { throw "Shadow copy $($result.ShadowID) was not found" }
@{ id = $shadow.ID; device = $shadow.DeviceObject; volume = '__VOLUME__' } | ConvertTo-Json -Compress
"#;

const DELETE_SCRIPT: &str = r#"
$ErrorActionPreference = 'Stop'
$shadow = Get-CimInstance Win32_ShadowCopy | Where-Object { $_.ID -eq '__ID__' } | Select-Object -First 1
if ($shadow) { Remove-CimInstance -InputObject $shadow | Out-Null }
"#;

/// Create a read-only shadow copy of one local drive and expose it through a
/// folder link under `%ProgramData%\GhostBackup\snapshots`.
pub fn create_snapshot(volume: &str) -> Result<Snapshot, String> {
    if !valid_volume(volume) {
        return Err(format!("Invalid volume: {volume}"));
    }
    let script = CREATE_SCRIPT.replace("__VOLUME__", volume);
    let output = run_powershell(&script)?;
    let mut snapshot = parse_snapshot(&output, volume)?;

    let mount = mount_path(volume, &snapshot.id);
    if let Err(error) = create_mount(&mount, &snapshot.device) {
        let _ = delete_snapshot(&snapshot.id);
        return Err(format!("Could not expose the VSS snapshot folder: {error}"));
    }
    snapshot.mount = mount.to_string_lossy().to_string();
    Ok(snapshot)
}

/// Delete one shadow copy. Deleting an already gone snapshot is not an error.
pub fn delete_snapshot(id: &str) -> Result<(), String> {
    if !valid_id(id) {
        return Err(format!("Invalid snapshot id: {id}"));
    }
    let script = DELETE_SCRIPT.replace("__ID__", id);
    run_powershell(&script).map(|_| ())
}

/// Remove the read-only folder link for a snapshot. Never touches paths
/// outside the service's own snapshot folder.
pub fn remove_mount(mount: &str) {
    if mount.trim().is_empty() {
        return;
    }
    let path = Path::new(mount);
    if path.parent() != Some(snapshots_dir().as_path()) {
        return;
    }
    if let Ok(meta) = fs::symlink_metadata(path) {
        if meta.file_type().is_symlink() || meta.is_dir() {
            let _ = fs::remove_dir(path);
        }
    }
}

fn mount_path(volume: &str, id: &str) -> PathBuf {
    let letter = volume
        .chars()
        .next()
        .map(|c| c.to_ascii_uppercase())
        .unwrap_or('X');
    let short: String = id
        .chars()
        .filter(|c| c.is_ascii_hexdigit())
        .take(8)
        .collect();
    snapshots_dir().join(format!("{letter}_{short}"))
}

#[cfg(windows)]
fn create_mount(link: &Path, device: &str) -> std::io::Result<()> {
    fs::create_dir_all(snapshots_dir())?;
    if fs::symlink_metadata(link).is_ok() {
        let _ = fs::remove_dir(link);
    }
    // The target needs a trailing separator to point at the volume root.
    let target = format!("{}\\", device.trim_end_matches('\\'));
    std::os::windows::fs::symlink_dir(target, link)
}

#[cfg(not(windows))]
fn create_mount(_link: &Path, _device: &str) -> std::io::Result<()> {
    Err(std::io::Error::other("VSS is only available on Windows"))
}

fn parse_snapshot(output: &str, volume: &str) -> Result<Snapshot, String> {
    for line in output.lines().rev() {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            continue;
        }
        if let Ok(mut snapshot) = serde_json::from_str::<Snapshot>(trimmed) {
            if !valid_id(&snapshot.id) || snapshot.device.is_empty() {
                return Err("VSS returned an invalid snapshot record".into());
            }
            snapshot.volume = volume.to_string();
            snapshot.mount = String::new();
            return Ok(snapshot);
        }
    }
    Err(format!(
        "VSS returned no snapshot data. Output: {}",
        output.trim()
    ))
}

const VSS_COMMAND_TIMEOUT_SECS: u64 = 120;

/// Run one child process with a hard deadline. On timeout the child is killed
/// so a stuck WMI or VSS call cannot hold the service lock forever.
fn run_command_with_timeout(
    mut command: std::process::Command,
    timeout: Duration,
) -> Result<std::process::Output, String> {
    use std::io::Read;
    use std::process::Stdio;
    use std::thread;
    use std::time::Instant;

    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = command
        .spawn()
        .map_err(|e| format!("Could not start command: {e}"))?;
    let mut child_stdout = child
        .stdout
        .take()
        .ok_or_else(|| "Could not read command output".to_string())?;
    let mut child_stderr = child
        .stderr
        .take()
        .ok_or_else(|| "Could not read command errors".to_string())?;
    let stdout_reader = thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = child_stdout.read_to_end(&mut buf);
        buf
    });
    let stderr_reader = thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = child_stderr.read_to_end(&mut buf);
        buf
    });

    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                if started.elapsed() >= timeout {
                    let _ = child.kill();
                    let _ = child.wait();
                    let _ = stdout_reader.join();
                    let _ = stderr_reader.join();
                    return Err(format!(
                        "Command timed out after {} seconds",
                        timeout.as_secs()
                    ));
                }
                thread::sleep(Duration::from_millis(25));
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("Could not wait for command: {e}"));
            }
        }
    };
    let stdout = stdout_reader.join().unwrap_or_default();
    let stderr = stderr_reader.join().unwrap_or_default();
    Ok(std::process::Output {
        status,
        stdout,
        stderr,
    })
}

#[cfg(windows)]
fn run_powershell(script: &str) -> Result<String, String> {
    use std::os::windows::process::CommandExt;
    use std::process::Command;

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    let mut command = Command::new("powershell.exe");
    command
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ])
        .creation_flags(CREATE_NO_WINDOW);
    let output = run_command_with_timeout(command, Duration::from_secs(VSS_COMMAND_TIMEOUT_SECS))
        .map_err(|e| format!("PowerShell for VSS failed: {e}"))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let message = stderr.trim();
        return Err(if message.is_empty() {
            format!(
                "VSS command failed with exit code {:?}",
                output.status.code()
            )
        } else {
            format!("VSS command failed: {message}")
        });
    }
    Ok(String::from_utf8_lossy(&output.stdout).to_string())
}

#[cfg(not(windows))]
fn run_powershell(_script: &str) -> Result<String, String> {
    Err("VSS is only available on Windows".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_single_json_line() {
        let out = "some warning\n{\"id\":\"01234567-89ab-cdef-0123-456789abcdef\",\"device\":\"\\\\\\\\?\\\\GLOBALROOT\\\\Device\\\\HarddiskVolumeShadowCopy3\",\"volume\":\"C:\\\\\"}\n";
        let snap = parse_snapshot(out, r"C:\").unwrap();
        assert_eq!(snap.id, "01234567-89ab-cdef-0123-456789abcdef");
        assert!(snap.device.starts_with(r"\\?\GLOBALROOT\Device\"));
        assert_eq!(snap.volume, r"C:\");
        assert!(snap.mount.is_empty());
    }

    #[test]
    fn rejects_bad_snapshot_data() {
        assert!(parse_snapshot("not json", r"C:\").is_err());
        assert!(parse_snapshot(r#"{"id":"short","device":"x"}"#, r"C:\").is_err());
        assert!(parse_snapshot(
            r#"{"id":"01234567-89ab-cdef-0123-456789abcdef","device":""}"#,
            r"C:\"
        )
        .is_err());
    }

    #[test]
    fn rejects_bad_inputs_before_calling_windows() {
        assert!(create_snapshot("not-a-drive").is_err());
        assert!(delete_snapshot("bad id!").is_err());
    }

    #[test]
    fn mount_path_uses_drive_and_short_id() {
        let path = mount_path(r"C:\", "01234567-89ab-cdef-0123-456789abcdef");
        assert!(path.ends_with("C_01234567"));
        assert_eq!(path.parent(), Some(snapshots_dir().as_path()));
    }

    #[test]
    fn remove_mount_ignores_paths_outside_snapshot_folder() {
        // Must not throw or delete anything for an unexpected path.
        remove_mount(r"C:\Windows\System32");
        remove_mount("");
    }

    #[cfg(windows)]
    #[test]
    fn command_timeout_kills_stuck_process() {
        use std::process::Command;

        let mut command = Command::new("powershell.exe");
        command.args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Start-Sleep -Seconds 10",
        ]);
        let started = std::time::Instant::now();
        let result = run_command_with_timeout(command, Duration::from_millis(150));
        assert!(result.is_err());
        assert!(result.unwrap_err().contains("timed out"));
        assert!(started.elapsed() < Duration::from_secs(5));
    }

    #[cfg(windows)]
    #[test]
    fn command_captures_output() {
        use std::process::Command;

        let mut command = Command::new("powershell.exe");
        command.args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Write-Output ok",
        ]);
        let output = run_command_with_timeout(command, Duration::from_secs(20)).unwrap();
        assert!(output.status.success());
        assert!(String::from_utf8_lossy(&output.stdout).contains("ok"));
    }
}
