//! Offline drive copy: mirror the encrypted backup store to a removable drive
//! and eject the drive through the Windows API.

use std::collections::HashSet;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

use pyo3::exceptions::PyOSError;
use sha2::{Digest, Sha256};
use pyo3::prelude::*;
use pyo3::types::PyDict;

const MARKER_NAME: &str = ".ghostbackup-offline";
const SKIP_SUFFIXES: &[&str] = &[".ghosttmp", ".ghostcopy", ".ghostrestore"];

#[derive(Debug, Default, PartialEq)]
pub struct SyncResult {
    pub copied: usize,
    pub deleted: usize,
    pub skipped: usize,
    pub verified: usize,
    pub bytes_copied: u64,
    pub files: usize,
}

fn is_skipped(name: &str) -> bool {
    SKIP_SUFFIXES.iter().any(|suffix| name.ends_with(suffix))
}

fn collect_files(root: &Path, current: &Path, out: &mut Vec<PathBuf>) -> io::Result<()> {
    for entry in fs::read_dir(current)? {
        let entry = entry?;
        let path = entry.path();
        let file_type = entry.file_type()?;
        if file_type.is_dir() {
            collect_files(root, &path, out)?;
        } else if file_type.is_file() {
            let name = entry.file_name();
            let name_text = name.to_string_lossy();
            if is_skipped(&name_text) || name_text == MARKER_NAME {
                continue;
            }
            if let Ok(rel) = path.strip_prefix(root) {
                out.push(rel.to_path_buf());
            }
        }
    }
    Ok(())
}

fn remove_empty_dirs(current: &Path) -> io::Result<()> {
    for entry in fs::read_dir(current)? {
        let entry = entry?;
        if entry.file_type()?.is_dir() {
            let path = entry.path();
            remove_empty_dirs(&path)?;
            let _ = fs::remove_dir(&path);
        }
    }
    Ok(())
}

fn hash_file(path: &Path) -> Result<(u64, [u8; 32]), String> {
    let mut file = File::open(path)
        .map_err(|e| format!("Could not read {}: {e}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1024 * 1024];
    let mut total = 0u64;
    loop {
        let read = file
            .read(&mut buf)
            .map_err(|e| format!("Could not read {}: {e}", path.display()))?;
        if read == 0 {
            break;
        }
        hasher.update(&buf[..read]);
        total += read as u64;
    }
    let mut digest = [0u8; 32];
    digest.copy_from_slice(&hasher.finalize());
    Ok((total, digest))
}

fn copy_and_verify(src: &Path, tmp: &Path) -> Result<u64, String> {
    let mut reader = File::open(src)
        .map_err(|e| format!("Could not read {}: {e}", src.display()))?;
    let mut writer = File::create(tmp)
        .map_err(|e| format!("Could not copy {}: {e}", src.display()))?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1024 * 1024];
    let mut total = 0u64;
    loop {
        let read = reader
            .read(&mut buf)
            .map_err(|e| format!("Could not read {}: {e}", src.display()))?;
        if read == 0 {
            break;
        }
        hasher.update(&buf[..read]);
        writer
            .write_all(&buf[..read])
            .map_err(|e| format!("Could not copy {}: {e}", src.display()))?;
        total += read as u64;
    }
    writer
        .flush()
        .and_then(|_| writer.sync_all())
        .map_err(|e| format!("Could not flush copy of {}: {e}", src.display()))?;
    drop(writer);
    let mut expected = [0u8; 32];
    expected.copy_from_slice(&hasher.finalize());
    let (readback_len, readback_hash) = hash_file(tmp)?;
    if readback_len != total || readback_hash != expected {
        return Err(format!(
            "Offline copy verification failed for {}: copied data does not match the source",
            src.display()
        ));
    }
    Ok(total)
}

fn copy_file(src: &Path, dst: &Path) -> Result<u64, String> {
    if let Some(parent) = dst.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("Could not create folder {}: {e}", parent.display()))?;
    }
    let mut tmp_name = dst
        .file_name()
        .ok_or_else(|| format!("Invalid destination path: {}", dst.display()))?
        .to_os_string();
    tmp_name.push(".ghostcopy");
    let tmp = dst.with_file_name(tmp_name);
    let size = match copy_and_verify(src, &tmp) {
        Ok(size) => size,
        Err(err) => {
            let _ = fs::remove_file(&tmp);
            return Err(err);
        }
    };
    if let Err(e) = fs::rename(&tmp, dst) {
        let _ = fs::remove_file(&tmp);
        return Err(format!("Could not finish copy to {}: {e}", dst.display()));
    }
    Ok(size)
}

fn sync_tree_inner(src: &str, dst: &str) -> Result<SyncResult, String> {
    let src_path = PathBuf::from(src);
    if !src_path.is_dir() {
        return Err(format!("Backup store folder not found: {src}"));
    }
    let dst_path = PathBuf::from(dst);
    if !dst_path.exists() {
        fs::create_dir_all(&dst_path)
            .map_err(|e| format!("Could not create offline copy folder {dst}: {e}"))?;
    }
    if !dst_path.is_dir() {
        return Err(format!("Offline copy target is not a folder: {dst}"));
    }

    let src_canon = fs::canonicalize(&src_path)
        .map_err(|e| format!("Could not read backup store folder: {e}"))?;
    let dst_canon = fs::canonicalize(&dst_path)
        .map_err(|e| format!("Could not read offline copy folder: {e}"))?;
    if dst_canon == src_canon
        || dst_canon.starts_with(&src_canon)
        || src_canon.starts_with(&dst_canon)
    {
        return Err(
            "Offline copy folder must not be the same as, inside, or above the backup store"
                .to_string(),
        );
    }

    let marker = dst_canon.join(MARKER_NAME);
    let mut existing = fs::read_dir(&dst_canon)
        .map_err(|e| format!("Could not read offline copy folder: {e}"))?;
    if existing.next().is_some() && !marker.is_file() {
        return Err(
            "Offline copy folder is not empty. Choose an empty folder or one made by GhostBackup"
                .to_string(),
        );
    }
    if !marker.is_file() {
        fs::write(&marker, b"GhostBackup offline copy folder\n")
            .map_err(|e| format!("Could not write the offline folder marker: {e}"))?;
    }

    let mut source_files: Vec<PathBuf> = Vec::new();
    collect_files(&src_canon, &src_canon, &mut source_files)
        .map_err(|e| format!("Could not scan backup store: {e}"))?;
    source_files.sort();

    let source_set: HashSet<PathBuf> = source_files.iter().cloned().collect();
    let mut result = SyncResult {
        files: source_files.len(),
        ..Default::default()
    };

    for rel in &source_files {
        let src_file = src_canon.join(rel);
        let dst_file = dst_canon.join(rel);
        let src_size = match fs::metadata(&src_file) {
            Ok(meta) => meta.len(),
            Err(_) => continue,
        };
        // shortcut: size-only compare; chunk and recipe paths are immutable and
        // Python rewrites the manifest snapshot after the copy.
        if let Ok(dst_meta) = fs::metadata(&dst_file) {
            if dst_meta.is_file() && dst_meta.len() == src_size {
                result.skipped += 1;
                continue;
            }
        }
        let copied_bytes = copy_file(&src_file, &dst_file)?;
        result.copied += 1;
        result.verified += 1;
        result.bytes_copied += copied_bytes;
    }

    let mut dest_files: Vec<PathBuf> = Vec::new();
    collect_files(&dst_canon, &dst_canon, &mut dest_files)
        .map_err(|e| format!("Could not scan offline copy folder: {e}"))?;
    for rel in dest_files {
        if source_set.contains(&rel) {
            continue;
        }
        let stale = dst_canon.join(&rel);
        fs::remove_file(&stale)
            .map_err(|e| format!("Could not remove old file {}: {e}", stale.display()))?;
        result.deleted += 1;
    }
    let _ = remove_empty_dirs(&dst_canon);

    Ok(result)
}

#[pyfunction]
pub fn sync_tree<'py>(
    py: Python<'py>,
    src: String,
    dst: String,
) -> PyResult<Bound<'py, PyDict>> {
    let result = py
        .allow_threads(move || sync_tree_inner(&src, &dst))
        .map_err(PyOSError::new_err)?;
    let dict = PyDict::new(py);
    dict.set_item("copied", result.copied)?;
    dict.set_item("deleted", result.deleted)?;
    dict.set_item("skipped", result.skipped)?;
    dict.set_item("verified", result.verified)?;
    dict.set_item("bytes_copied", result.bytes_copied)?;
    dict.set_item("files", result.files)?;
    Ok(dict)
}

fn drive_root(path: &str) -> Result<String, String> {
    let trimmed = path.trim();
    if trimmed.starts_with("\\\\") || trimmed.starts_with("//") {
        return Err("Network paths cannot be ejected automatically".to_string());
    }
    let bytes = trimmed.as_bytes();
    if bytes.len() >= 2 && bytes[1] == b':' && bytes[0].is_ascii_alphabetic() {
        let letter = (bytes[0] as char).to_ascii_uppercase();
        return Ok(format!("{letter}:\\"));
    }
    Err("Offline copy path must start with a drive letter, for example E:\\".to_string())
}

#[cfg(not(windows))]
fn eject_platform(_path: &str) -> Result<(), String> {
    Err("Automatic eject is only available on Windows".to_string())
}

#[cfg(windows)]
mod winapi {
    use std::ffi::c_void;

    pub type HANDLE = *mut c_void;
    pub type BOOL = i32;

    pub const INVALID_HANDLE_VALUE: HANDLE = (-1isize) as HANDLE;
    pub const GENERIC_READ: u32 = 0x8000_0000;
    pub const GENERIC_WRITE: u32 = 0x4000_0000;
    pub const FILE_SHARE_READ: u32 = 0x0000_0001;
    pub const FILE_SHARE_WRITE: u32 = 0x0000_0002;
    pub const OPEN_EXISTING: u32 = 3;
    pub const DRIVE_REMOVABLE: u32 = 2;
    pub const FSCTL_LOCK_VOLUME: u32 = 0x0009_0018;
    pub const FSCTL_DISMOUNT_VOLUME: u32 = 0x0009_0020;
    pub const IOCTL_STORAGE_MEDIA_REMOVAL: u32 = 0x002D_4804;
    pub const IOCTL_STORAGE_EJECT_MEDIA: u32 = 0x002D_4808;

    #[link(name = "kernel32")]
    extern "system" {
        pub fn CreateFileW(
            lpfilename: *const u16,
            dwdesiredaccess: u32,
            dwsharemode: u32,
            lpsecurityattributes: *mut c_void,
            dwcreationdisposition: u32,
            dwflagsandattributes: u32,
            htemplatefile: HANDLE,
        ) -> HANDLE;
        pub fn DeviceIoControl(
            hdevice: HANDLE,
            dwiocontrolcode: u32,
            lpinbuffer: *mut c_void,
            nlinbuffersize: u32,
            lpoutbuffer: *mut c_void,
            noutbuffersize: u32,
            lpbytesreturned: *mut u32,
            lpoverlapped: *mut c_void,
        ) -> BOOL;
        pub fn FlushFileBuffers(hfile: HANDLE) -> BOOL;
        pub fn CloseHandle(hobject: HANDLE) -> BOOL;
        pub fn GetDriveTypeW(lprootpathname: *const u16) -> u32;
        pub fn GetLastError() -> u32;
    }
}

#[cfg(windows)]
fn wide(text: &str) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    std::ffi::OsStr::new(text)
        .encode_wide()
        .chain(std::iter::once(0))
        .collect()
}

#[cfg(windows)]
fn last_error_text() -> String {
    let code = unsafe { winapi::GetLastError() };
    io::Error::from_raw_os_error(code as i32).to_string()
}

#[cfg(windows)]
fn eject_platform(path: &str) -> Result<(), String> {
    use std::ptr::null_mut;
    use winapi::*;

    let root = drive_root(path)?;
    let root_wide = wide(&root);
    let drive_type = unsafe { GetDriveTypeW(root_wide.as_ptr()) };
    if drive_type != DRIVE_REMOVABLE {
        return Err(
            "Offline copy target is not a removable drive. Unplug the drive manually.".to_string(),
        );
    }

    let device = format!("\\\\.\\{}", &root[..2]);
    let device_wide = wide(&device);
    let handle = unsafe {
        CreateFileW(
            device_wide.as_ptr(),
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            null_mut(),
            OPEN_EXISTING,
            0,
            null_mut(),
        )
    };
    if handle == INVALID_HANDLE_VALUE {
        return Err(format!("Could not open the drive: {}", last_error_text()));
    }

    let mut outcome = Ok(());
    unsafe {
        let _ = FlushFileBuffers(handle);
        let mut returned: u32 = 0;

        if DeviceIoControl(
            handle,
            FSCTL_LOCK_VOLUME,
            null_mut(),
            0,
            null_mut(),
            0,
            &mut returned,
            null_mut(),
        ) == 0
        {
            let err = last_error_text();
            outcome = Err(format!(
                "Could not lock the drive (close open files and try again): {err}"
            ));
        } else if DeviceIoControl(
            handle,
            FSCTL_DISMOUNT_VOLUME,
            null_mut(),
            0,
            null_mut(),
            0,
            &mut returned,
            null_mut(),
        ) == 0
        {
            let err = last_error_text();
            outcome = Err(format!("Could not dismount the drive: {err}"));
        } else {
            let mut prevent: u8 = 0;
            if DeviceIoControl(
                handle,
                IOCTL_STORAGE_MEDIA_REMOVAL,
                &mut prevent as *mut u8 as *mut std::ffi::c_void,
                1,
                null_mut(),
                0,
                &mut returned,
                null_mut(),
            ) == 0
            {
                let err = last_error_text();
                outcome = Err(format!("Could not allow media removal: {err}"));
            } else if DeviceIoControl(
                handle,
                IOCTL_STORAGE_EJECT_MEDIA,
                null_mut(),
                0,
                null_mut(),
                0,
                &mut returned,
                null_mut(),
            ) == 0
            {
                let err = last_error_text();
                outcome = Err(format!("Could not eject the drive: {err}"));
            }
        }
        CloseHandle(handle);
    }
    outcome
}

#[pyfunction]
pub fn eject_drive(py: Python<'_>, path: String) -> PyResult<()> {
    py.allow_threads(move || eject_platform(&path))
        .map_err(PyOSError::new_err)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "ghostbackup_offline_{}_{}_{}",
            tag,
            std::process::id(),
            nanos
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn drive_root_parses_letters_and_rejects_other_paths() {
        assert_eq!(drive_root("E:\\GhostBackup").unwrap(), "E:\\");
        assert_eq!(drive_root("e:/backup").unwrap(), "E:\\");
        assert!(drive_root("\\\\server\\share").is_err());
        assert!(drive_root("/mnt/usb").is_err());
        assert!(drive_root("C").is_err());
    }

    #[test]
    fn sync_tree_copies_changed_files_and_removes_old_ones() {
        let root = temp_dir("sync");
        let src = root.join("ssd");
        let dst = root.join("offline");
        fs::create_dir_all(src.join(".ghostbackup/chunks")).unwrap();
        fs::create_dir_all(src.join("Docs/run_1")).unwrap();
        fs::write(src.join(".ghostbackup/chunks/a.gbc"), b"chunk").unwrap();
        fs::write(src.join("Docs/run_1/ledger.json"), b"recipe").unwrap();
        fs::write(src.join("Docs/run_1/old.ghosttmp"), b"temp").unwrap();

        let first = sync_tree_inner(
            src.to_str().unwrap(),
            dst.to_str().unwrap(),
        )
        .unwrap();
        assert_eq!(first.copied, 2);
        assert_eq!(first.deleted, 0);
        assert!(dst.join(MARKER_NAME).is_file());
        assert!(!dst.join("Docs/run_1/old.ghosttmp").exists());

        // Second sync skips unchanged files.
        let second = sync_tree_inner(
            src.to_str().unwrap(),
            dst.to_str().unwrap(),
        )
        .unwrap();
        assert_eq!(second.copied, 0);
        assert_eq!(second.skipped, 2);

        // A file removed from the store is removed from the offline copy too.
        fs::remove_file(src.join("Docs/run_1/ledger.json")).unwrap();
        fs::write(src.join("Docs/run_1/new.json"), b"new recipe").unwrap();
        let third = sync_tree_inner(
            src.to_str().unwrap(),
            dst.to_str().unwrap(),
        )
        .unwrap();
        assert_eq!(third.copied, 1);
        assert_eq!(third.deleted, 1);
        assert!(!dst.join("Docs/run_1/ledger.json").exists());
        assert!(dst.join("Docs/run_1/new.json").is_file());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn sync_tree_refuses_non_empty_folder_without_marker() {
        let root = temp_dir("nonempty");
        let src = root.join("ssd");
        let dst = root.join("offline");
        fs::create_dir_all(&src).unwrap();
        fs::create_dir_all(&dst).unwrap();
        fs::write(src.join("a.bin"), b"a").unwrap();
        fs::write(dst.join("important.docx"), b"user file").unwrap();
        let err = sync_tree_inner(src.to_str().unwrap(), dst.to_str().unwrap()).unwrap_err();
        assert!(err.contains("not empty"));
        assert!(dst.join("important.docx").is_file());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn sync_tree_refuses_overlapping_folders() {
        let root = temp_dir("overlap");
        let src = root.join("ssd");
        fs::create_dir_all(src.join("inside")).unwrap();
        let err = sync_tree_inner(
            src.to_str().unwrap(),
            src.join("inside").to_str().unwrap(),
        )
        .unwrap_err();
        assert!(err.contains("must not be"));
        let _ = fs::remove_dir_all(&root);
    }

    #[cfg(windows)]
    #[test]
    fn eject_refuses_fixed_drive() {
        let err = eject_platform("C:\\").unwrap_err();
        assert!(err.to_lowercase().contains("removable"), "got: {err}");
    }
}
