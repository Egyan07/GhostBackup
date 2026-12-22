//! GhostBackup VSS snapshot service.
//!
//! Runs as a Windows service under LocalSystem so the desktop app can snapshot
//! open files without asking for administrator rights at every launch.
//! The backend talks to it over a local named pipe with a shared secret.

mod protocol;
mod server;
mod state;
mod vss;

use std::ffi::OsString;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use windows_service::service::{
    ServiceControl, ServiceControlAccept, ServiceExitCode, ServiceState, ServiceStatus, ServiceType,
};
use windows_service::service_control_handler::{self, ServiceControlHandlerResult};
use windows_service::service_dispatcher;
use windows_service::{define_windows_service, Result as ServiceResult};

const SERVICE_NAME: &str = "GhostBackupVSS";

define_windows_service!(ffi_service_main, service_main);

fn main() {
    match std::env::args().nth(1).as_deref() {
        Some("service") => {
            if let Err(error) = service_dispatcher::start(SERVICE_NAME, ffi_service_main) {
                eprintln!("ghostbackup-vss: could not start service: {error}");
                std::process::exit(1);
            }
        }
        Some("console") => {
            println!(
                "GhostBackup VSS service listening on {}",
                state::pipe_name()
            );
            let stop = Arc::new(AtomicBool::new(false));
            let runtime = tokio::runtime::Builder::new_multi_thread()
                .enable_all()
                .build()
                .expect("tokio runtime");
            if let Err(error) = runtime.block_on(server::run_server(stop)) {
                eprintln!("ghostbackup-vss: server stopped with error: {error}");
                std::process::exit(1);
            }
        }
        Some("version") | Some("--version") => {
            println!("{}", env!("CARGO_PKG_VERSION"));
        }
        _ => {
            eprintln!("Usage: ghostbackup-vss [service|console|version]");
            std::process::exit(2);
        }
    }
}

fn service_main(_arguments: Vec<OsString>) {
    if let Err(error) = run_service() {
        eprintln!("ghostbackup-vss: service error: {error}");
    }
}

fn run_service() -> ServiceResult<()> {
    let stop = Arc::new(AtomicBool::new(false));
    let handler_stop = stop.clone();

    let event_handler = move |control_event| -> ServiceControlHandlerResult {
        match control_event {
            ServiceControl::Stop | ServiceControl::Shutdown => {
                handler_stop.store(true, Ordering::SeqCst);
                server::wake_server();
                ServiceControlHandlerResult::NoError
            }
            ServiceControl::Interrogate => ServiceControlHandlerResult::NoError,
            _ => ServiceControlHandlerResult::NotImplemented,
        }
    };

    let status_handle = service_control_handler::register(SERVICE_NAME, event_handler)?;
    status_handle.set_service_status(ServiceStatus {
        service_type: ServiceType::OWN_PROCESS,
        current_state: ServiceState::Running,
        controls_accepted: ServiceControlAccept::STOP | ServiceControlAccept::SHUTDOWN,
        exit_code: ServiceExitCode::Win32(0),
        checkpoint: 0,
        wait_hint: Duration::from_secs(10),
        process_id: None,
    })?;

    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .map_err(|e| windows_service::Error::Winapi(std::io::Error::other(e)))?;
    let result = runtime.block_on(server::run_server(stop));

    let _ = status_handle.set_service_status(ServiceStatus {
        service_type: ServiceType::OWN_PROCESS,
        current_state: ServiceState::Stopped,
        controls_accepted: ServiceControlAccept::empty(),
        exit_code: ServiceExitCode::Win32(0),
        checkpoint: 0,
        wait_hint: Duration::from_secs(10),
        process_id: None,
    });

    result.map_err(windows_service::Error::Winapi)
}
