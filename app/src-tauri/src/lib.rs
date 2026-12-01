//! Jarvis control center. Milestone 1: app shell only.
//! Supervisor, kill switch, IPC and tray arrive in milestones 5–6.

use serde::Serialize;
use std::path::PathBuf;

#[derive(Serialize)]
struct AppInfo {
    version: &'static str,
    support_dir: String,
    log_dir: String,
}

fn home() -> PathBuf {
    std::env::var_os("HOME").map(PathBuf::from).unwrap_or_default()
}

/// Paths shared with the Python agent (see README).
pub fn support_dir() -> PathBuf {
    home().join("Library/Application Support/Jarvis")
}

pub fn log_dir() -> PathBuf {
    home().join("Library/Logs/Jarvis")
}

#[tauri::command]
fn app_info() -> AppInfo {
    AppInfo {
        version: env!("CARGO_PKG_VERSION"),
        support_dir: support_dir().display().to_string(),
        log_dir: log_dir().display().to_string(),
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![app_info])
        .run(tauri::generate_context!())
        .expect("error while running Jarvis");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_live_under_library() {
        assert!(support_dir().ends_with("Library/Application Support/Jarvis"));
        assert!(log_dir().ends_with("Library/Logs/Jarvis"));
    }
}
