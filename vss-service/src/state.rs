use std::env;
use std::fs;
use std::io::Write;
use std::path::PathBuf;

use crate::protocol::Snapshot;

#[cfg(test)]
pub(crate) static TEST_ENV_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

/// `%ProgramData%\GhostBackup` by default. Tests can override the two files.
pub fn data_dir() -> PathBuf {
    env::var_os("PROGRAMDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(r"C:\ProgramData"))
        .join("GhostBackup")
}

pub fn token_path() -> PathBuf {
    env::var_os("GHOSTBACKUP_VSS_TOKEN_PATH")
        .map(PathBuf::from)
        .unwrap_or_else(|| data_dir().join("vss.token"))
}

pub fn state_path() -> PathBuf {
    env::var_os("GHOSTBACKUP_VSS_STATE_PATH")
        .map(PathBuf::from)
        .unwrap_or_else(|| data_dir().join("vss_state.json"))
}

/// Folder that holds read-only snapshot links while a backup is running.
pub fn snapshots_dir() -> PathBuf {
    env::var_os("GHOSTBACKUP_VSS_MOUNT_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| data_dir().join("snapshots"))
}

pub fn pipe_name() -> String {
    env::var("GHOSTBACKUP_VSS_PIPE").unwrap_or_else(|_| r"\\.\pipe\ghostbackup-vss-v1".to_string())
}

/// Load the tracked snapshots. A missing or damaged file is treated as empty
/// so one bad write cannot stop the service.
pub fn load_state() -> Vec<Snapshot> {
    let path = state_path();
    let text = match fs::read_to_string(&path) {
        Ok(t) => t,
        Err(_) => return Vec::new(),
    };
    serde_json::from_str::<Vec<Snapshot>>(&text).unwrap_or_default()
}

/// Write the snapshot list atomically through a temp file and rename.
pub fn save_state(snapshots: &[Snapshot]) -> Result<(), String> {
    let path = state_path();
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("Could not create state folder: {e}"))?;
    }
    let tmp = path.with_extension("json.tmp");
    let text = serde_json::to_string(snapshots)
        .map_err(|e| format!("Could not encode snapshot state: {e}"))?;
    let mut file =
        fs::File::create(&tmp).map_err(|e| format!("Could not write snapshot state: {e}"))?;
    file.write_all(text.as_bytes())
        .map_err(|e| format!("Could not write snapshot state: {e}"))?;
    file.sync_all()
        .map_err(|e| format!("Could not flush snapshot state: {e}"))?;
    drop(file);
    fs::rename(&tmp, &path).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        format!("Could not replace snapshot state: {e}")
    })?;
    Ok(())
}

/// Read the shared secret from disk. Empty means the installer has not run.
pub fn read_token() -> String {
    fs::read_to_string(token_path())
        .map(|s| s.trim().to_string())
        .unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn state_round_trip_and_bad_file_falls_back_to_empty() {
        let _guard = TEST_ENV_LOCK.lock().unwrap();
        let dir = std::env::temp_dir().join(format!("gb-vss-state-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let state_file = dir.join("vss_state.json");
        env::set_var("GHOSTBACKUP_VSS_STATE_PATH", &state_file);

        let snapshots = vec![Snapshot {
            id: "01234567-89ab-cdef-0123-456789abcdef".into(),
            device: r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy7".into(),
            volume: r"C:\".into(),
            mount: r"C:\ProgramData\GhostBackup\snapshots\C_01234567".into(),
        }];
        save_state(&snapshots).unwrap();
        assert_eq!(load_state(), snapshots);

        fs::write(&state_file, "{broken").unwrap();
        assert!(load_state().is_empty());

        env::remove_var("GHOSTBACKUP_VSS_STATE_PATH");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn missing_token_reads_as_empty() {
        let _guard = TEST_ENV_LOCK.lock().unwrap();
        env::set_var(
            "GHOSTBACKUP_VSS_TOKEN_PATH",
            std::env::temp_dir().join("gb-vss-missing-token-file"),
        );
        assert_eq!(read_token(), "");
        env::remove_var("GHOSTBACKUP_VSS_TOKEN_PATH");
    }
}
