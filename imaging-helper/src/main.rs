//! GhostBackup imaging helper.
//!
//! The backend starts this helper with Windows administrator rights for one
//! image or restore job. It exposes raw disk read and write over a loopback
//! TCP connection protected by a random one-time token. Disk work stays here
//! so the normal backend process never needs administrator rights.

mod server;

use std::env;

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.iter().any(|a| a == "--version" || a == "-V") {
        println!("{}", env!("CARGO_PKG_VERSION"));
        return;
    }

    let mut port: Option<u16> = None;
    let mut token: Option<String> = None;
    let mut index = 0;
    while index < args.len() {
        match args[index].as_str() {
            "--port" => {
                index += 1;
                port = args.get(index).and_then(|v| v.parse::<u16>().ok());
            }
            "--token" => {
                index += 1;
                token = args.get(index).cloned();
            }
            _ => {}
        }
        index += 1;
    }

    let Some(port) = port else {
        eprintln!("Usage: ghostbackup-imaging --port <port> --token <token>");
        std::process::exit(2);
    };
    let Some(token) = token.filter(|t| !t.is_empty()) else {
        eprintln!("A non-empty --token is required");
        std::process::exit(2);
    };

    if let Err(error) = server::run(port, token) {
        eprintln!("ghostbackup-imaging: {error}");
        std::process::exit(1);
    }
}
