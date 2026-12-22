//! Platform disk discovery and raw target opening.

use std::fs::{self, File, OpenOptions};
use std::path::{Path, PathBuf};

#[allow(dead_code)]
#[derive(Debug, Clone)]
pub struct DiskInfo {
    pub id: String,
    pub label: String,
    pub size: u64,
    pub path: String,
}

pub fn human_size(bytes: u64) -> String {
    const UNITS: [&str; 5] = ["B", "KB", "MB", "GB", "TB"];
    let mut value = bytes as f64;
    let mut index = 0usize;
    while value >= 1024.0 && index < UNITS.len() - 1 {
        value /= 1024.0;
        index += 1;
    }
    if index == 0 || value >= 10.0 {
        format!("{:.0} {}", value, UNITS[index])
    } else {
        format!("{:.1} {}", value, UNITS[index])
    }
}

pub fn is_store_root(path: &Path) -> bool {
    path.join(".ghostbackup").join("images").is_dir()
}

fn scan_for_stores(base: &Path, depth: u8, out: &mut Vec<PathBuf>) {
    if is_store_root(base) {
        let canonical = fs::canonicalize(base).unwrap_or_else(|_| base.to_path_buf());
        if !out.contains(&canonical) {
            out.push(canonical);
        }
        return;
    }
    if depth == 0 || !base.is_dir() {
        return;
    }
    let Ok(entries) = fs::read_dir(base) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if name.starts_with('$')
            || name.starts_with('.')
            || matches!(
                name.as_str(),
                "Windows"
                    | "System Volume Information"
                    | "Recovery"
                    | "Program Files"
                    | "Program Files (x86)"
                    | "ProgramData"
            )
        {
            continue;
        }
        if entry.file_type().map(|t| t.is_dir()).unwrap_or(false) {
            scan_for_stores(&entry.path(), depth - 1, out);
        }
    }
}

#[cfg(windows)]
mod win {
    use super::*;
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;

    const IOCTL_DISK_GET_LENGTH_INFO: u32 = 0x0007_405C;
    const IOCTL_STORAGE_GET_DEVICE_NUMBER: u32 = 0x002D_1080;

    #[repr(C)]
    struct LengthInfo {
        length: i64,
    }

    #[repr(C)]
    struct StorageDeviceNumber {
        device_type: u32,
        device_number: u32,
        partition_number: u32,
    }

    extern "system" {
        fn DeviceIoControl(
            handle: *mut c_void,
            code: u32,
            in_buffer: *mut c_void,
            in_size: u32,
            out_buffer: *mut c_void,
            out_size: u32,
            bytes_returned: *mut u32,
            overlapped: *mut c_void,
        ) -> i32;
        fn GetSystemDirectoryW(buffer: *mut u16, size: u32) -> u32;
    }

    fn ioctl(
        file: &File,
        code: u32,
        out_buffer: *mut c_void,
        out_size: u32,
    ) -> Result<(), String> {
        let mut returned = 0u32;
        let ok = unsafe {
            DeviceIoControl(
                file.as_raw_handle() as *mut c_void,
                code,
                std::ptr::null_mut(),
                0,
                out_buffer,
                out_size,
                &mut returned,
                std::ptr::null_mut(),
            )
        };
        if ok == 0 {
            return Err(std::io::Error::last_os_error().to_string());
        }
        Ok(())
    }

    fn disk_size(file: &File) -> Result<u64, String> {
        let mut info = LengthInfo { length: 0 };
        ioctl(
            file,
            IOCTL_DISK_GET_LENGTH_INFO,
            &mut info as *mut _ as *mut c_void,
            std::mem::size_of::<LengthInfo>() as u32,
        )?;
        if info.length <= 0 {
            return Err("disk size is not available".into());
        }
        Ok(info.length as u64)
    }

    fn system_drive_letter() -> Option<char> {
        let mut buffer = [0u16; 260];
        let length = unsafe { GetSystemDirectoryW(buffer.as_mut_ptr(), buffer.len() as u32) };
        if length == 0 || length as usize > buffer.len() {
            return None;
        }
        let text = String::from_utf16_lossy(&buffer[..length as usize]);
        text.chars()
            .next()
            .map(|c| c.to_ascii_uppercase())
            .filter(|c| c.is_ascii_alphabetic())
    }

    /// Physical disk number that holds the running Windows system, if any.
    /// In Windows PE the system drive is X: (a RAM disk), so this returns None.
    fn system_physical_disk() -> Option<u32> {
        let letter = system_drive_letter()?;
        let volume_path = format!(r"\\.\{letter}:");
        let file = OpenOptions::new().read(true).open(&volume_path).ok()?;
        let mut info = StorageDeviceNumber {
            device_type: 0,
            device_number: 0,
            partition_number: 0,
        };
        ioctl(
            &file,
            IOCTL_STORAGE_GET_DEVICE_NUMBER,
            &mut info as *mut _ as *mut c_void,
            std::mem::size_of::<StorageDeviceNumber>() as u32,
        )
        .ok()?;
        Some(info.device_number)
    }

    pub fn list_disks() -> Result<Vec<DiskInfo>, String> {
        let mut out = Vec::new();
        for number in 0u32..=31 {
            let path = format!(r"\\.\PhysicalDrive{number}");
            let Ok(file) = OpenOptions::new().read(true).write(true).open(&path) else {
                continue;
            };
            let Ok(size) = disk_size(&file) else {
                continue;
            };
            if size == 0 {
                continue;
            }
            let system_note = if system_physical_disk() == Some(number) {
                " (running Windows system - blocked)"
            } else {
                ""
            };
            out.push(DiskInfo {
                id: number.to_string(),
                label: format!("Disk {number}: {}{system_note}", human_size(size)),
                size,
                path,
            });
        }
        if out.is_empty() {
            return Err(
                "No physical disks were found. Run this tool as administrator.".into(),
            );
        }
        Ok(out)
    }

    pub fn open_disk_target(disk_id: &str, required_size: u64) -> Result<(File, u64), String> {
        let number: u32 = disk_id
            .trim()
            .parse()
            .map_err(|_| format!("Invalid disk number: {disk_id}"))?;
        if let Some(system_disk) = system_physical_disk() {
            if system_disk == number {
                return Err(format!(
                    "Refusing to restore to disk {number}: it holds the running Windows system."
                ));
            }
        }
        let path = format!(r"\\.\PhysicalDrive{number}");
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(&path)
            .map_err(|e| format!("Could not open {path} for restore: {e}"))?;
        let size = disk_size(&file)?;
        if size < required_size {
            return Err(format!(
                "Target disk {number} is too small: {} bytes, image needs {required_size} bytes.",
                size
            ));
        }
        Ok((file, size))
    }

    pub fn find_store_roots() -> Vec<PathBuf> {
        let mut out = Vec::new();
        let system_letter = system_drive_letter();
        for letter in b'A'..=b'Z' {
            let ch = letter as char;
            if matches!(ch, 'A' | 'B') || Some(ch) == system_letter {
                continue;
            }
            let root = PathBuf::from(format!("{ch}:\\"));
            if root.exists() {
                scan_for_stores(&root, 2, &mut out);
            }
        }
        out
    }
}

#[cfg(not(windows))]
mod unix {
    use super::*;

    fn is_whole_disk(name: &str) -> bool {
        if name.starts_with("sd") || name.starts_with("vd") || name.starts_with("hd") {
            return name.len() >= 3 && name[2..].chars().all(|c| c.is_ascii_alphabetic());
        }
        if let Some(rest) = name.strip_prefix("nvme") {
            let Some((_, tail)) = rest.rsplit_once('n') else {
                return false;
            };
            return !tail.is_empty()
                && tail.chars().all(|c| c.is_ascii_digit())
                && !tail.contains('p');
        }
        if let Some(rest) = name.strip_prefix("mmcblk") {
            return !rest.is_empty() && rest.chars().all(|c| c.is_ascii_digit());
        }
        false
    }

    fn is_mounted(disk_id: &str) -> bool {
        let prefix = format!("/dev/{disk_id}");
        let Ok(mounts) = fs::read_to_string("/proc/mounts") else {
            return false;
        };
        mounts.lines().any(|line| {
            line.split_whitespace()
                .next()
                .map(|source| source == prefix || source.starts_with(&prefix))
                .unwrap_or(false)
        })
    }

    pub fn list_disks() -> Result<Vec<DiskInfo>, String> {
        let base = Path::new("/sys/class/block");
        let entries = fs::read_dir(base)
            .map_err(|e| format!("Could not read /sys/class/block: {e}"))?;
        let mut out = Vec::new();
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            if !is_whole_disk(&name) {
                continue;
            }
            let size_text = match fs::read_to_string(base.join(&name).join("size")) {
                Ok(text) => text,
                Err(_) => continue,
            };
            let sectors: u64 = match size_text.trim().parse() {
                Ok(value) => value,
                Err(_) => continue,
            };
            if sectors == 0 {
                continue;
            }
            let dev = format!("/dev/{name}");
            if !Path::new(&dev).exists() {
                continue;
            }
            let size = sectors.saturating_mul(512);
            let mounted = if is_mounted(&name) {
                " (mounted - blocked)"
            } else {
                ""
            };
            out.push(DiskInfo {
                id: name.clone(),
                label: format!("/dev/{name}: {}{mounted}", human_size(size)),
                size,
                path: dev,
            });
        }
        out.sort_by(|a, b| a.id.cmp(&b.id));
        if out.is_empty() {
            return Err("No physical disks were found.".into());
        }
        Ok(out)
    }

    pub fn open_disk_target(disk_id: &str, required_size: u64) -> Result<(File, u64), String> {
        let disks = list_disks()?;
        let disk = disks
            .into_iter()
            .find(|d| d.id == disk_id.trim())
            .ok_or_else(|| format!("Disk {disk_id} was not found"))?;
        if is_mounted(&disk.id) {
            return Err(format!(
                "Disk {} is mounted. Unmount it before restore and try again.",
                disk.id
            ));
        }
        if disk.size < required_size {
            return Err(format!(
                "Target disk {} is too small: {} bytes, image needs {required_size} bytes.",
                disk.id, disk.size
            ));
        }
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .open(&disk.path)
            .map_err(|e| format!("Could not open {} for restore: {e}", disk.path))?;
        Ok((file, disk.size))
    }

    pub fn find_store_roots() -> Vec<PathBuf> {
        let mut out = Vec::new();
        for base in ["/mnt", "/media", "/run/media"] {
            let path = Path::new(base);
            if path.is_dir() {
                scan_for_stores(path, 3, &mut out);
            }
        }
        out
    }
}

#[cfg(windows)]
pub use win::{find_store_roots, list_disks, open_disk_target};
#[cfg(not(windows))]
pub use unix::{find_store_roots, list_disks, open_disk_target};
