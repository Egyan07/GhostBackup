use std::collections::HashMap;
use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::net::TcpStream;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use self::platform::LockedVolume;


const MAX_DATA_BYTES: u64 = 16 * 1024 * 1024;
const MAX_REQUEST_BYTES: usize = 64 * 1024;
const MAX_DISK_NUMBER: u64 = 128;
const SHADOW_PREFIX: &str = r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy";

const FSCTL_LOCK_VOLUME: u32 = 0x0009_0018;
const FSCTL_DISMOUNT_VOLUME: u32 = 0x0009_0020;
const IOCTL_DISK_UPDATE_PROPERTIES: u32 = 0x0007_0100;

pub fn run(port: u16, token: String) -> Result<(), String> {
    let stream = connect_with_retry(port)?;
    let _ = stream.set_nodelay(true);
    let write_stream = stream.try_clone().map_err(|e| format!("Could not clone socket: {e}"))?;
    let mut reader = BufReader::new(stream);
    let mut writer = write_stream;

    let hello = read_json_line(&mut reader)?;
    let sent = hello.get("token").and_then(Value::as_str).unwrap_or("");
    if !constant_time_eq(sent.as_bytes(), token.as_bytes()) {
        let _ = write_json(&mut writer, &json!({"ok": false, "error": "Unauthorized"}));
        return Err("Unauthorized".into());
    }
    write_json(
        &mut writer,
        &json!({"ok": true, "version": env!("CARGO_PKG_VERSION")}),
    )?;

    let mut state = State::default();
    loop {
        let request = match read_json_line(&mut reader) {
            Ok(value) => value,
            Err(_) => break,
        };
        let cmd = request.get("cmd").and_then(Value::as_str).unwrap_or("");
        match cmd {
            "ping" => {
                write_json(&mut writer, &json!({"ok": true}))?;
            }
            "read" => match handle_read(&mut state, &request) {
                Ok(data) => {
                    let header = json!({"ok": true, "length": data.len()}).to_string();
                    writer
                        .write_all(header.as_bytes())
                        .and_then(|_| writer.write_all(b"\n"))
                        .and_then(|_| writer.write_all(&data))
                        .and_then(|_| writer.flush())
                        .map_err(|e| format!("Could not send read data: {e}"))?;
                }
                Err(error) => {
                    write_json(&mut writer, &json!({"ok": false, "error": error}))?;
                }
            },
            "write" => {
                let length = match as_u64(&request, "length") {
                    Ok(value) if value > 0 && value <= MAX_DATA_BYTES => value as usize,
                    _ => {
                        write_json(
                            &mut writer,
                            &json!({"ok": false, "error": "Invalid write length"}),
                        )?;
                        break;
                    }
                };
                let mut data = vec![0u8; length];
                if let Err(error) = reader.read_exact(&mut data) {
                    let _ = write_json(
                        &mut writer,
                        &json!({"ok": false, "error": format!("Could not read write data: {error}")}),
                    );
                    break;
                }
                let offset = match as_u64(&request, "offset") {
                    Ok(value) => value,
                    Err(error) => {
                        write_json(&mut writer, &json!({"ok": false, "error": error}))?;
                        continue;
                    }
                };
                let response = match handle_write(&mut state, offset, &data) {
                    Ok(()) => json!({"ok": true}),
                    Err(error) => json!({"ok": false, "error": error}),
                };
                write_json(&mut writer, &response)?;
            }
            "zero" => {
                let response = match (as_u64(&request, "offset"), as_u64(&request, "length")) {
                    (Ok(offset), Ok(length)) if length > 0 => {
                        match handle_zero(&mut state, offset, length) {
                            Ok(()) => json!({"ok": true}),
                            Err(error) => json!({"ok": false, "error": error}),
                        }
                    }
                    _ => json!({"ok": false, "error": "Invalid zero range"}),
                };
                write_json(&mut writer, &response)?;
            }
            "open_target" => {
                let response = match open_target(&mut state, &request) {
                    Ok(target_size) => json!({"ok": true, "target_size": target_size}),
                    Err(error) => json!({"ok": false, "error": error}),
                };
                write_json(&mut writer, &response)?;
            }
            "close_target" => {
                let response = match close_target(&mut state) {
                    Ok(()) => json!({"ok": true}),
                    Err(error) => json!({"ok": false, "error": error}),
                };
                write_json(&mut writer, &response)?;
            }
            "shutdown" => {
                let _ = close_target(&mut state);
                write_json(&mut writer, &json!({"ok": true}))?;
                break;
            }
            other => {
                write_json(
                    &mut writer,
                    &json!({"ok": false, "error": format!("Unknown command: {other}")}),
                )?;
            }
        }
    }
    let _ = close_target(&mut state);
    Ok(())
}

fn connect_with_retry(port: u16) -> Result<TcpStream, String> {
    let address = format!("127.0.0.1:{port}");
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        match TcpStream::connect(&address) {
            Ok(stream) => return Ok(stream),
            Err(error) if Instant::now() < deadline => {
                let _ = error;
                thread::sleep(Duration::from_millis(100));
            }
            Err(error) => return Err(format!("Could not connect to backend on {address}: {error}")),
        }
    }
}

fn constant_time_eq(left: &[u8], right: &[u8]) -> bool {
    if left.len() != right.len() {
        return false;
    }
    let mut diff = 0u8;
    for (a, b) in left.iter().zip(right.iter()) {
        diff |= a ^ b;
    }
    diff == 0
}

fn read_json_line(reader: &mut BufReader<TcpStream>) -> Result<Value, String> {
    let mut line = Vec::new();
    loop {
        let available = reader
            .fill_buf()
            .map_err(|e| format!("Could not read request: {e}"))?;
        if available.is_empty() {
            if line.is_empty() {
                return Err("Connection closed".into());
            }
            break;
        }
        let newline = available.iter().position(|&byte| byte == b'\n');
        let take_len = match newline {
            Some(pos) => pos + 1,
            None => available.len(),
        };
        if line.len() + take_len > MAX_REQUEST_BYTES {
            return Err("Request is too large".into());
        }
        line.extend_from_slice(&available[..take_len]);
        reader.consume(take_len);
        if newline.is_some() {
            break;
        }
    }
    let text = String::from_utf8(line).map_err(|_| "Request is not valid UTF-8".to_string())?;
    serde_json::from_str(text.trim()).map_err(|e| format!("Invalid request JSON: {e}"))
}

fn write_json(writer: &mut TcpStream, value: &Value) -> Result<(), String> {
    let mut text = value.to_string();
    text.push('\n');
    writer
        .write_all(text.as_bytes())
        .and_then(|_| writer.flush())
        .map_err(|e| format!("Could not send response: {e}"))
}

fn as_u64(request: &Value, key: &str) -> Result<u64, String> {
    request
        .get(key)
        .and_then(Value::as_u64)
        .ok_or_else(|| format!("Missing or invalid {key}"))
}

fn valid_shadow_device(device: &str) -> bool {
    let Some(rest) = device.strip_prefix(SHADOW_PREFIX) else {
        return false;
    };
    !rest.is_empty() && rest.len() <= 6 && rest.bytes().all(|b| b.is_ascii_digit())
}

fn disk_path(number: u64) -> String {
    format!(r"\\.\PhysicalDrive{number}")
}

fn normalise_volume(letter: &str) -> Option<char> {
    let trimmed = letter.trim();
    let bytes = trimmed.as_bytes();
    if bytes.len() == 1 || (bytes.len() == 2 && bytes[1] == b':') {
        let ch = bytes[0] as char;
        if ch.is_ascii_alphabetic() {
            return Some(ch.to_ascii_uppercase());
        }
    }
    None
}

fn check_target_not_system(volumes: &[String], system_drive: Option<char>) -> Result<(), String> {
    for volume in volumes {
        if let Some(letter) = normalise_volume(volume) {
            if system_drive == Some(letter) {
                return Err(format!(
                    "Refusing to write to the disk that holds Windows (volume {letter}:)"
                ));
            }
        }
    }
    Ok(())
}

#[derive(Default)]
struct State {
    readers: HashMap<String, File>,
    target: Option<Target>,
}

struct Target {
    kind: String,
    file: File,
    _locked_volumes: Vec<LockedVolume>,
    target_size: u64,
    vhd: Option<platform::VirtualDisk>,
}

fn handle_read(state: &mut State, request: &Value) -> Result<Vec<u8>, String> {
    let source = request
        .get("source")
        .and_then(Value::as_str)
        .ok_or_else(|| "Missing read source".to_string())?;
    let key = match source {
        "disk" => {
            let disk = as_u64(request, "disk")?;
            if disk > MAX_DISK_NUMBER {
                return Err("Disk number is out of range".into());
            }
            disk_path(disk)
        }
        "shadow" => {
            let device = request
                .get("device")
                .and_then(Value::as_str)
                .ok_or_else(|| "Missing shadow device".to_string())?;
            if !valid_shadow_device(device) {
                return Err("Invalid shadow device path".into());
            }
            device.to_string()
        }
        _ => return Err("Read source must be disk or shadow".into()),
    };
    let offset = as_u64(request, "offset")?;
    let length = as_u64(request, "length")?;
    if length == 0 || length > MAX_DATA_BYTES {
        return Err("Invalid read length".into());
    }

    if !state.readers.contains_key(&key) {
        let file = File::open(&key).map_err(|e| format!("Could not open read source {key}: {e}"))?;
        state.readers.insert(key.clone(), file);
    }
    let file = state
        .readers
        .get_mut(&key)
        .ok_or_else(|| "Read source is not open".to_string())?;
    file.seek(SeekFrom::Start(offset))
        .map_err(|e| format!("Could not seek read source: {e}"))?;
    let mut data = vec![0u8; length as usize];
    file.read_exact(&mut data)
        .map_err(|e| format!("Could not read source data: {e}"))?;
    Ok(data)
}

fn handle_write(state: &mut State, offset: u64, data: &[u8]) -> Result<(), String> {
    let target = state
        .target
        .as_mut()
        .ok_or_else(|| "No restore target is open".to_string())?;
    if offset.saturating_add(data.len() as u64) > target.target_size {
        return Err("Write is past the end of the target".into());
    }
    target
        .file
        .seek(SeekFrom::Start(offset))
        .map_err(|e| format!("Could not seek target: {e}"))?;
    target
        .file
        .write_all(data)
        .map_err(|e| format!("Could not write to target: {e}"))
}

fn handle_zero(state: &mut State, offset: u64, length: u64) -> Result<(), String> {
    let target = state
        .target
        .as_mut()
        .ok_or_else(|| "No restore target is open".to_string())?;
    if offset.saturating_add(length) > target.target_size {
        return Err("Zero range is past the end of the target".into());
    }
    target
        .file
        .seek(SeekFrom::Start(offset))
        .map_err(|e| format!("Could not seek target: {e}"))?;
    let zeros = vec![0u8; 1024 * 1024];
    let mut remaining = length;
    while remaining > 0 {
        let take = remaining.min(zeros.len() as u64) as usize;
        target
            .file
            .write_all(&zeros[..take])
            .map_err(|e| format!("Could not zero target: {e}"))?;
        remaining -= take as u64;
    }
    Ok(())
}

fn open_target(state: &mut State, request: &Value) -> Result<u64, String> {
    if state.target.is_some() {
        return Err("A restore target is already open".into());
    }
    let kind = request
        .get("kind")
        .and_then(Value::as_str)
        .ok_or_else(|| "Missing target kind".to_string())?;
    let required_size = as_u64(request, "size")?;
    if required_size == 0 {
        return Err("Target size must be greater than zero".into());
    }
    let target = match kind {
        "disk" => open_disk_target(request, required_size)?,
        "file" => open_file_target(request, required_size)?,
        "vhdx" => open_vhdx_target(request, required_size)?,
        _ => return Err(format!("Unsupported target kind: {kind}")),
    };
    let target_size = target.target_size;
    state.target = Some(target);
    Ok(target_size)
}

fn open_file_target(request: &Value, size: u64) -> Result<Target, String> {
    let path = request
        .get("path")
        .and_then(Value::as_str)
        .filter(|p| !p.trim().is_empty())
        .ok_or_else(|| "Missing target file path".to_string())?;
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(true)
        .open(path)
        .map_err(|e| format!("Could not create target file: {e}"))?;
    file.set_len(size)
        .map_err(|e| format!("Could not size target file: {e}"))?;
    Ok(Target {
        kind: "file".into(),
        file,
        _locked_volumes: Vec::new(),
        target_size: size,
        vhd: None,
    })
}

fn open_disk_target(request: &Value, required_size: u64) -> Result<Target, String> {
    let disk = as_u64(request, "disk")?;
    if disk > MAX_DISK_NUMBER {
        return Err("Disk number is out of range".into());
    }
    let volumes: Vec<String> = request
        .get("volumes")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(|item| item.as_str().map(str::to_string))
                .collect()
        })
        .unwrap_or_default();

    let system_drive = platform::system_drive_letter();
    check_target_not_system(&volumes, system_drive)?;

    let mut locked = Vec::new();
    for volume in &volumes {
        let Some(letter) = normalise_volume(volume) else {
            continue;
        };
        let volume_path = format!(r"\\.\{letter}:");
        let handle = OpenOptions::new()
            .read(true)
            .write(true)
            .open(&volume_path)
            .map_err(|e| format!("Could not open volume {letter}: before restore: {e}"))?;
        platform::device_io_control(&handle, FSCTL_LOCK_VOLUME).map_err(|code| {
            format!(
                "Could not lock volume {letter}: (Windows error {code}). Close programs using it first."
            )
        })?;
        platform::device_io_control(&handle, FSCTL_DISMOUNT_VOLUME).map_err(|code| {
            format!("Could not dismount volume {letter}: (Windows error {code})")
        })?;
        locked.push(LockedVolume { _handle: handle });
    }

    let path = disk_path(disk);
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .open(&path)
        .map_err(|e| format!("Could not open {path} for restore: {e}"))?;
    let target_size = platform::file_size(&file)
        .map_err(|code| format!("Could not read target disk size (Windows error {code})"))?;
    if target_size < required_size {
        return Err(format!(
            "Target disk is too small: {target_size} bytes, image needs {required_size} bytes"
        ));
    }
    Ok(Target {
        kind: "disk".into(),
        file,
        _locked_volumes: locked,
        target_size,
        vhd: None,
    })
}

fn open_vhdx_target(request: &Value, required_size: u64) -> Result<Target, String> {
    let path = request
        .get("path")
        .and_then(Value::as_str)
        .filter(|p| !p.trim().is_empty())
        .ok_or_else(|| "Missing VHDX target path".to_string())?;
    let (file, vhd, target_size) = platform::open_vhdx(path, required_size)?;
    Ok(Target {
        kind: "vhdx".into(),
        file,
        _locked_volumes: Vec::new(),
        target_size,
        vhd: Some(vhd),
    })
}

fn close_target(state: &mut State) -> Result<(), String> {
    let Some(target) = state.target.take() else {
        return Ok(());
    };
    let Target {
        kind,
        mut file,
        _locked_volumes,
        target_size: _,
        vhd,
    } = target;
    let flush = file
        .flush()
        .map_err(|e| format!("Could not flush restore target: {e}"));
    if kind == "disk" {
        let _ = platform::device_io_control(&file, IOCTL_DISK_UPDATE_PROPERTIES);
    }
    drop(file);
    drop(_locked_volumes);
    if let Some(virtual_disk) = vhd {
        virtual_disk.detach();
    }
    flush
}

mod platform {
    use std::fs::File;

    pub struct LockedVolume {
        pub _handle: File,
    }

    #[cfg(windows)]
    pub struct VirtualDisk {
        handle: *mut std::ffi::c_void,
    }

    #[cfg(windows)]
    impl VirtualDisk {
        pub fn detach(self) {
            unsafe {
                let _ = virtdisk::DetachVirtualDisk(self.handle, 0, 0);
                let _ = virtdisk::CloseHandle(self.handle);
            }
        }
    }

    #[cfg(not(windows))]
    pub struct VirtualDisk;

    #[cfg(not(windows))]
    impl VirtualDisk {
        pub fn detach(self) {}
    }

    #[cfg(windows)]
    pub fn open_vhdx(path: &str, required_size: u64) -> Result<(File, VirtualDisk, u64), String> {
        use std::ffi::c_void;
        use std::os::windows::ffi::OsStrExt;
        use std::path::Path;

        if Path::new(path).exists() {
            return Err("Target VHDX file already exists. Pick a new file name.".into());
        }
        let rounded = round_vhdx_size(required_size);
        let wide_path: Vec<u16> = std::ffi::OsStr::new(path)
            .encode_wide()
            .chain(std::iter::once(0))
            .collect();
        let vst = virtdisk::VirtualStorageType {
            device_id: 3,
            vendor_id: virtdisk::VHDX_VENDOR,
        };
        let create = virtdisk::CreateParams {
            version: 2,
            _pad: 0,
            data: virtdisk::CreateData {
                unique_id: virtdisk::Guid { d1: 0, d2: 0, d3: 0, d4: [0; 8] },
                maximum_size: rounded,
                block_size: 0,
                sector_size: 512,
                physical_sector_size: 512,
                parent_path: std::ptr::null(),
                source_path: std::ptr::null(),
                open_flags: 0,
                parent_vst: virtdisk::VirtualStorageType {
                    device_id: 0,
                    vendor_id: virtdisk::ZERO_VENDOR,
                },
                source_vst: virtdisk::VirtualStorageType {
                    device_id: 0,
                    vendor_id: virtdisk::ZERO_VENDOR,
                },
                resiliency_guid: virtdisk::Guid { d1: 0, d2: 0, d3: 0, d4: [0; 8] },
            },
        };
        let mut create_handle: *mut c_void = std::ptr::null_mut();
        let result = unsafe {
            virtdisk::CreateVirtualDisk(
                &vst,
                wide_path.as_ptr(),
                0, // Version 2 requires VIRTUAL_DISK_ACCESS_NONE
                std::ptr::null_mut(),
                1, // CREATE_VIRTUAL_DISK_FLAG_FULL_PHYSICAL_ALLOCATION
                0,
                &create,
                std::ptr::null_mut(),
                &mut create_handle,
            )
        };
        if result != 0 {
            return Err(format!(
                "Could not create the VHDX file (Windows error {result}). Make sure there is enough free disk space."
            ));
        }
        unsafe {
            let _ = virtdisk::CloseHandle(create_handle);
        }

        let mut open_handle: *mut c_void = std::ptr::null_mut();
        let open_params = virtdisk::OpenParams {
            version: 1,
            rw_depth: 1,
        };
        let result = unsafe {
            virtdisk::OpenVirtualDisk(
                &vst,
                wide_path.as_ptr(),
                0x000e_0000, // ATTACH_RW | GET_INFO | DETACH
                0,
                &open_params,
                &mut open_handle,
            )
        };
        if result != 0 {
            let _ = std::fs::remove_file(path);
            return Err(format!("Could not open the new VHDX file (Windows error {result})"));
        }

        let attach_params = virtdisk::AttachParams {
            version: 1,
            reserved: 0,
        };
        let result = unsafe {
            virtdisk::AttachVirtualDisk(
                open_handle,
                std::ptr::null_mut(),
                2, // ATTACH_VIRTUAL_DISK_FLAG_NO_DRIVE_LETTER
                0,
                &attach_params,
                std::ptr::null_mut(),
            )
        };
        if result != 0 {
            unsafe {
                let _ = virtdisk::CloseHandle(open_handle);
            }
            let _ = std::fs::remove_file(path);
            return Err(format!("Could not attach the VHDX file (Windows error {result})"));
        }

        let mut physical_path = [0u16; 260];
        let mut path_size = (physical_path.len() * 2) as u32;
        let mut path_result = 1u32;
        for _ in 0..30 {
            path_result = unsafe {
                virtdisk::GetVirtualDiskPhysicalPath(
                    open_handle,
                    &mut path_size,
                    physical_path.as_mut_ptr(),
                )
            };
            if path_result == 0 {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
        if path_result != 0 {
            unsafe {
                let _ = virtdisk::DetachVirtualDisk(open_handle, 0, 0);
                let _ = virtdisk::CloseHandle(open_handle);
            }
            let _ = std::fs::remove_file(path);
            return Err(format!(
                "Could not find the attached VHDX disk (Windows error {path_result})"
            ));
        }
        let length = (path_size as usize / 2).min(physical_path.len());
        let device_path = String::from_utf16_lossy(&physical_path[..length])
            .trim_end_matches('\0')
            .to_string();
        let file = match std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(&device_path)
        {
            Ok(file) => file,
            Err(error) => {
                unsafe {
                    let _ = virtdisk::DetachVirtualDisk(open_handle, 0, 0);
                    let _ = virtdisk::CloseHandle(open_handle);
                }
                let _ = std::fs::remove_file(path);
                return Err(format!("Could not open the attached VHDX disk: {error}"));
            }
        };
        Ok((file, VirtualDisk { handle: open_handle }, rounded))
    }

    #[cfg(not(windows))]
    pub fn open_vhdx(_path: &str, _required_size: u64) -> Result<(File, VirtualDisk, u64), String> {
        Err("VHDX restore is only available on Windows".into())
    }

    pub fn round_vhdx_size(size: u64) -> u64 {
        const MIB: u64 = 1024 * 1024;
        let rounded = ((size + MIB - 1) / MIB) * MIB;
        rounded.max(3 * MIB)
    }

    #[cfg(windows)]
    pub fn system_drive_letter() -> Option<char> {
        extern "system" {
            fn GetSystemDirectoryW(buffer: *mut u16, size: u32) -> u32;
        }
        let mut buffer = [0u16; 260];
        let length = unsafe { GetSystemDirectoryW(buffer.as_mut_ptr(), buffer.len() as u32) };
        if length == 0 || length as usize > buffer.len() {
            return None;
        }
        let text = String::from_utf16_lossy(&buffer[..length as usize]);
        text.chars().next().map(|c| c.to_ascii_uppercase())
    }

    #[cfg(not(windows))]
    pub fn system_drive_letter() -> Option<char> {
        None
    }

    #[cfg(windows)]
    pub fn device_io_control(file: &File, code: u32) -> Result<(), u32> {
        use std::ffi::c_void;
        use std::os::windows::io::AsRawHandle;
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
        }
        let mut bytes_returned = 0u32;
        let ok = unsafe {
            DeviceIoControl(
                file.as_raw_handle() as *mut c_void,
                code,
                std::ptr::null_mut(),
                0,
                std::ptr::null_mut(),
                0,
                &mut bytes_returned,
                std::ptr::null_mut(),
            )
        };
        if ok == 0 {
            Err(std::io::Error::last_os_error().raw_os_error().unwrap_or(0) as u32)
        } else {
            Ok(())
        }
    }

    #[cfg(not(windows))]
    pub fn device_io_control(_file: &File, _code: u32) -> Result<(), u32> {
        Err(1)
    }

    #[cfg(windows)]
    pub fn file_size(file: &File) -> Result<u64, u32> {
        use std::ffi::c_void;
        use std::os::windows::io::AsRawHandle;
        extern "system" {
            fn GetFileSizeEx(handle: *mut c_void, size: *mut i64) -> i32;
        }
        let mut size = 0i64;
        let ok = unsafe { GetFileSizeEx(file.as_raw_handle() as *mut c_void, &mut size) };
        if ok == 0 || size < 0 {
            Err(std::io::Error::last_os_error().raw_os_error().unwrap_or(0) as u32)
        } else {
            Ok(size as u64)
        }
    }

    #[cfg(not(windows))]
    pub fn file_size(file: &File) -> Result<u64, u32> {
        file.metadata().map(|m| m.len()).map_err(|_| 1)
    }

    #[cfg(windows)]
    mod virtdisk {
        use std::ffi::c_void;

        #[repr(C)]
        #[derive(Clone, Copy)]
        pub struct Guid {
            pub d1: u32,
            pub d2: u16,
            pub d3: u16,
            pub d4: [u8; 8],
        }

        pub const VHDX_VENDOR: Guid = Guid {
            d1: 0xec98_4aec,
            d2: 0xa0f9,
            d3: 0x47e9,
            d4: [0x90, 0x1f, 0x71, 0x41, 0x5a, 0x66, 0x34, 0x5b],
        };

        pub const ZERO_VENDOR: Guid = Guid {
            d1: 0,
            d2: 0,
            d3: 0,
            d4: [0; 8],
        };

        #[repr(C)]
        pub struct VirtualStorageType {
            pub device_id: u32,
            pub vendor_id: Guid,
        }

        #[repr(C)]
        pub struct CreateData {
            pub unique_id: Guid,
            pub maximum_size: u64,
            pub block_size: u32,
            pub sector_size: u32,
            pub physical_sector_size: u32,
            pub parent_path: *const u16,
            pub source_path: *const u16,
            pub open_flags: u32,
            pub parent_vst: VirtualStorageType,
            pub source_vst: VirtualStorageType,
            pub resiliency_guid: Guid,
        }

        #[repr(C)]
        pub struct CreateParams {
            pub version: u32,
            pub _pad: u32,
            pub data: CreateData,
        }

        #[repr(C)]
        pub struct OpenParams {
            pub version: u32,
            pub rw_depth: u32,
        }

        #[repr(C)]
        pub struct AttachParams {
            pub version: u32,
            pub reserved: u32,
        }

        #[link(name = "virtdisk")]
        extern "system" {
            pub fn CreateVirtualDisk(
                vst: *const VirtualStorageType,
                path: *const u16,
                access: u32,
                security: *mut c_void,
                flags: u32,
                provider: u32,
                params: *const CreateParams,
                overlapped: *mut c_void,
                handle: *mut *mut c_void,
            ) -> u32;
            pub fn OpenVirtualDisk(
                vst: *const VirtualStorageType,
                path: *const u16,
                access: u32,
                flags: u32,
                params: *const OpenParams,
                handle: *mut *mut c_void,
            ) -> u32;
            pub fn AttachVirtualDisk(
                handle: *mut c_void,
                security: *mut c_void,
                flags: u32,
                provider: u32,
                params: *const AttachParams,
                overlapped: *mut c_void,
            ) -> u32;
            pub fn DetachVirtualDisk(handle: *mut c_void, flags: u32, provider: u32) -> u32;
            pub fn GetVirtualDiskPhysicalPath(
                handle: *mut c_void,
                size: *mut u32,
                path: *mut u16,
            ) -> u32;
            pub fn CloseHandle(handle: *mut c_void) -> i32;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compares_tokens_exactly() {
        assert!(constant_time_eq(b"secret-token", b"secret-token"));
        assert!(!constant_time_eq(b"secret-token", b"secret-tokeN"));
        assert!(!constant_time_eq(b"secret-token", b"short"));
        assert!(!constant_time_eq(b"", b"x"));
        assert!(constant_time_eq(b"", b""));
    }

    #[test]
    fn accepts_only_shadow_device_paths() {
        assert!(valid_shadow_device(
            r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy7"
        ));
        assert!(!valid_shadow_device(
            r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy"
        ));
        assert!(!valid_shadow_device(
            r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy7\..\x"
        ));
        assert!(!valid_shadow_device(r"\\.\PhysicalDrive0"));
        assert!(!valid_shadow_device(
            r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy1234567"
        ));
    }

    #[test]
    fn normalises_volume_letters() {
        assert_eq!(normalise_volume("c:"), Some('C'));
        assert_eq!(normalise_volume("D"), Some('D'));
        assert_eq!(normalise_volume("C:\\"), None);
        assert_eq!(normalise_volume("1:"), None);
        assert_eq!(normalise_volume(""), None);
    }

    #[test]
    fn rounds_vhdx_size_to_megabytes_and_minimum() {
        assert_eq!(platform::round_vhdx_size(1), 3 * 1024 * 1024);
        assert_eq!(platform::round_vhdx_size(4 * 1024 * 1024 + 1), 5 * 1024 * 1024);
        assert_eq!(platform::round_vhdx_size(8 * 1024 * 1024), 8 * 1024 * 1024);
    }

    #[test]
    fn blocks_system_drive_in_target_volumes() {
        assert!(check_target_not_system(&["D:".into()], Some('C')).is_ok());
        assert!(check_target_not_system(&["c:".into()], Some('C')).is_err());
        assert!(check_target_not_system(&["C".into()], Some('C')).is_err());
        assert!(check_target_not_system(&[], Some('C')).is_ok());
    }

    #[test]
    fn file_target_write_zero_and_bounds() {
        let dir = std::env::temp_dir().join(format!("gb-imaging-helper-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("target.img");
        let request = json!({"path": path.to_string_lossy(), "size": 16});
        let target = open_file_target(&request, 16).unwrap();
        let mut state = State {
            readers: HashMap::new(),
            target: Some(target),
        };
        handle_write(&mut state, 4, b"abcd").unwrap();
        handle_zero(&mut state, 8, 4).unwrap();
        assert!(handle_write(&mut state, 14, b"abcd").is_err());
        assert!(handle_zero(&mut state, 12, 8).is_err());
        close_target(&mut state).unwrap();
        let data = std::fs::read(&path).unwrap();
        assert_eq!(data.len(), 16);
        assert_eq!(&data[4..8], b"abcd");
        assert_eq!(&data[8..12], &[0, 0, 0, 0]);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_bad_read_and_write_requests() {
        let mut state = State::default();
        assert!(handle_read(&mut state, &json!({"source": "disk", "disk": 0, "offset": 0, "length": 0})).is_err());
        assert!(handle_read(&mut state, &json!({"source": "shadow", "device": r"\\.\PhysicalDrive0", "offset": 0, "length": 4})).is_err());
        assert!(handle_write(&mut state, 0, b"x").is_err());
        assert!(handle_zero(&mut state, 0, 1).is_err());
    }
}
