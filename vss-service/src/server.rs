use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::windows::named_pipe::{NamedPipeServer, ServerOptions};

use crate::protocol::{
    constant_time_eq, normalise_volume, valid_id, valid_volume, Request, Response,
};
use crate::state::{load_state, pipe_name, read_token, save_state};
use crate::vss;

// One action at a time keeps the snapshot state file consistent.
static REQUEST_LOCK: Mutex<()> = Mutex::new(());

const MAX_REQUEST_BYTES: usize = 64 * 1024;

/// Wake a blocked `connect()` so the service can stop when Windows asks it to.
pub fn wake_server() {
    let name = pipe_name();
    let _ = std::thread::spawn(move || {
        let _ = std::fs::OpenOptions::new().write(true).open(name);
    });
}

pub async fn run_server(stop: Arc<AtomicBool>) -> std::io::Result<()> {
    let name = pipe_name();
    loop {
        if stop.load(Ordering::SeqCst) {
            break;
        }
        let server = create_pipe_server(&name)?;
        server.connect().await?;
        if stop.load(Ordering::SeqCst) {
            break;
        }
        tokio::spawn(async move {
            let _ = handle_connection(server).await;
        });
    }
    Ok(())
}

/// Create one pipe instance with a DACL that lets authenticated local users
/// connect. Token auth still gates every action.
#[cfg(windows)]
fn create_pipe_server(name: &str) -> std::io::Result<NamedPipeServer> {
    use std::ffi::c_void;
    use std::mem::size_of;
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Authorization::ConvertStringSecurityDescriptorToSecurityDescriptorW;
    use windows_sys::Win32::Security::{PSECURITY_DESCRIPTOR, SECURITY_ATTRIBUTES};

    let sddl: Vec<u16> = "D:(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGW;;;AU)\0"
        .encode_utf16()
        .collect();
    let mut sd: PSECURITY_DESCRIPTOR = std::ptr::null_mut();
    let ok = unsafe {
        ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.as_ptr(),
            1,
            &mut sd,
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return Err(std::io::Error::last_os_error());
    }

    let mut attrs = SECURITY_ATTRIBUTES {
        nLength: size_of::<SECURITY_ATTRIBUTES>() as u32,
        lpSecurityDescriptor: sd,
        bInheritHandle: 0,
    };
    let result = unsafe {
        ServerOptions::new().create_with_security_attributes_raw(
            name,
            &mut attrs as *mut SECURITY_ATTRIBUTES as *mut c_void,
        )
    };
    unsafe {
        LocalFree(sd);
    }
    result
}

#[cfg(not(windows))]
fn create_pipe_server(_name: &str) -> std::io::Result<NamedPipeServer> {
    Err(std::io::Error::other(
        "Named pipes are only available on Windows",
    ))
}

async fn handle_connection(mut pipe: NamedPipeServer) -> std::io::Result<()> {
    let mut buffer = Vec::new();
    let mut chunk = [0u8; 4096];

    loop {
        let read = tokio::time::timeout(Duration::from_secs(30), pipe.read(&mut chunk)).await;
        let n = match read {
            Ok(Ok(0)) | Err(_) => break,
            Ok(Ok(n)) => n,
            Ok(Err(e)) => return Err(e),
        };
        buffer.extend_from_slice(&chunk[..n]);
        if buffer.len() > MAX_REQUEST_BYTES {
            let response = Response::error("Request is too large");
            write_response(&mut pipe, &response).await;
            return Ok(());
        }
        if buffer.contains(&b'\n') {
            break;
        }
    }

    let line = String::from_utf8_lossy(&buffer);
    let line = line.lines().next().unwrap_or("").trim();
    let response = match serde_json::from_str::<Request>(line) {
        Ok(request) => tokio::task::spawn_blocking(move || handle_request(request))
            .await
            .unwrap_or_else(|_| Response::error("VSS service request failed")),
        Err(_) => Response::error("Invalid request"),
    };
    write_response(&mut pipe, &response).await;
    Ok(())
}

async fn write_response(pipe: &mut NamedPipeServer, response: &Response) {
    let mut text = serde_json::to_string(response)
        .unwrap_or_else(|_| r#"{"ok":false,"error":"Could not encode response"}"#.to_string());
    text.push('\n');
    let _ = tokio::time::timeout(Duration::from_secs(10), pipe.write_all(text.as_bytes())).await;
    let _ = tokio::time::timeout(Duration::from_secs(10), pipe.flush()).await;
}

/// Execute one request. Tests call this directly without a pipe.
pub fn handle_request(request: Request) -> Response {
    let expected = read_token();
    if expected.is_empty() {
        return Response::error("VSS service token is missing. Run the installer again.");
    }
    if !constant_time_eq(&request.token, &expected) {
        return Response::error("Unauthorized");
    }

    let _guard = match REQUEST_LOCK.lock() {
        Ok(g) => g,
        Err(poisoned) => poisoned.into_inner(),
    };

    match request.action.as_str() {
        "status" => {
            let mut resp = Response::ok();
            resp.version = Some(env!("CARGO_PKG_VERSION").to_string());
            resp.snapshots = Some(load_state().len());
            resp
        }
        "create" => create_action(request.volume.as_deref()),
        "delete" => delete_action(request.id.as_deref()),
        "cleanup" => cleanup_action(),
        other => Response::error(format!("Unknown action: {other}")),
    }
}

fn create_action(volume: Option<&str>) -> Response {
    let volume = match volume {
        Some(v) if valid_volume(v) => normalise_volume(v),
        _ => return Response::error("Invalid or missing volume"),
    };
    let snapshot = match vss::create_snapshot(&volume) {
        Ok(s) => s,
        Err(e) => return Response::error(e),
    };
    let mut state = load_state();
    state.push(snapshot.clone());
    if let Err(e) = save_state(&state) {
        let _ = vss::delete_snapshot(&snapshot.id);
        return Response::error(e);
    }
    let mut resp = Response::ok();
    resp.id = Some(snapshot.id);
    resp.device = Some(snapshot.device);
    resp.mount = Some(snapshot.mount);
    resp.volume = Some(snapshot.volume);
    resp
}

fn delete_action(id: Option<&str>) -> Response {
    let id = match id {
        Some(v) if valid_id(v) => v.to_string(),
        _ => return Response::error("Invalid or missing snapshot id"),
    };
    let state = load_state();
    if let Some(snapshot) = state.iter().find(|s| s.id == id) {
        vss::remove_mount(&snapshot.mount);
    }
    if let Err(e) = vss::delete_snapshot(&id) {
        return Response::error(e);
    }
    let before = state.len();
    let remaining: Vec<_> = state.into_iter().filter(|s| s.id != id).collect();
    if let Err(e) = save_state(&remaining) {
        return Response::error(e);
    }
    let mut resp = Response::ok();
    resp.removed = Some(before.saturating_sub(remaining.len()));
    resp
}

fn cleanup_action() -> Response {
    let state = load_state();
    let mut remaining = Vec::new();
    let mut removed = 0usize;
    let mut last_error = None;
    for snapshot in state {
        vss::remove_mount(&snapshot.mount);
        match vss::delete_snapshot(&snapshot.id) {
            Ok(()) => removed += 1,
            Err(e) => {
                last_error = Some(e);
                remaining.push(snapshot);
            }
        }
    }
    if let Err(e) = save_state(&remaining) {
        return Response::error(e);
    }
    if removed == 0 && !remaining.is_empty() {
        if let Some(e) = last_error {
            return Response::error(e);
        }
    }
    let mut resp = Response::ok();
    resp.removed = Some(removed);
    resp.snapshots = Some(remaining.len());
    resp
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::Snapshot;
    use crate::state::{state_path, token_path, TEST_ENV_LOCK};
    use std::fs;

    fn setup() -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "gb-vss-server-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        std::env::set_var("GHOSTBACKUP_VSS_TOKEN_PATH", dir.join("vss.token"));
        std::env::set_var("GHOSTBACKUP_VSS_STATE_PATH", dir.join("vss_state.json"));
        fs::write(token_path(), "test-token\n").unwrap();
        dir
    }

    fn cleanup(dir: &std::path::Path) {
        let _ = fs::remove_dir_all(dir);
        std::env::remove_var("GHOSTBACKUP_VSS_TOKEN_PATH");
        std::env::remove_var("GHOSTBACKUP_VSS_STATE_PATH");
    }

    #[test]
    fn rejects_wrong_or_missing_token() {
        let _guard = TEST_ENV_LOCK.lock().unwrap();
        let dir = setup();
        let resp = handle_request(Request {
            token: "wrong".into(),
            action: "status".into(),
            volume: None,
            id: None,
        });
        assert!(!resp.ok);
        assert_eq!(resp.error.as_deref(), Some("Unauthorized"));

        let mut req: Request = serde_json::from_str(r#"{"token":"","action":"status"}"#).unwrap();
        req.token = "test-token".into();
        let resp = handle_request(req);
        assert!(resp.ok);
        assert_eq!(resp.version.as_deref(), Some(env!("CARGO_PKG_VERSION")));
        cleanup(&dir);
    }

    #[test]
    fn rejects_unknown_action_and_bad_volume() {
        let _guard = TEST_ENV_LOCK.lock().unwrap();
        let dir = setup();
        let bad_action = handle_request(Request {
            token: "test-token".into(),
            action: "explode".into(),
            volume: None,
            id: None,
        });
        assert!(!bad_action.ok);
        let bad_volume = handle_request(Request {
            token: "test-token".into(),
            action: "create".into(),
            volume: Some("not-a-drive".into()),
            id: None,
        });
        assert!(!bad_volume.ok);
        let bad_id = handle_request(Request {
            token: "test-token".into(),
            action: "delete".into(),
            volume: None,
            id: Some("bad id".into()),
        });
        assert!(!bad_id.ok);
        cleanup(&dir);
    }

    #[test]
    fn cleanup_keeps_snapshots_that_failed_to_delete() {
        let _guard = TEST_ENV_LOCK.lock().unwrap();
        let dir = setup();
        assert!(save_state(&[Snapshot {
            id: "not-valid".into(), // valid_id check makes delete fail before Windows call
            device: "x".into(),
            volume: r"C:\".into(),
            mount: String::new(),
        }])
        .is_ok());
        let resp = handle_request(Request {
            token: "test-token".into(),
            action: "cleanup".into(),
            volume: None,
            id: None,
        });
        assert!(!resp.ok);
        assert_eq!(load_state().len(), 1);
        assert!(state_path().exists());
        cleanup(&dir);
    }
}
