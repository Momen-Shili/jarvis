//! Paths shared with the Python agent (see README) and how to launch it.

use std::path::{Path, PathBuf};

fn home() -> PathBuf {
    std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
        .map(PathBuf::from)
        .unwrap_or_default()
}

/// macOS: ~/Library/Application Support/Jarvis, Windows: %APPDATA%\Jarvis
pub fn support_dir() -> PathBuf {
    if cfg!(windows) {
        std::env::var_os("APPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(|| home().join("AppData/Roaming"))
            .join("Jarvis")
    } else {
        home().join("Library/Application Support/Jarvis")
    }
}

/// macOS: ~/Library/Logs/Jarvis, Windows: %LOCALAPPDATA%\Jarvis\Logs
pub fn log_dir() -> PathBuf {
    if cfg!(windows) {
        std::env::var_os("LOCALAPPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(|| home().join("AppData/Local"))
            .join("Jarvis")
            .join("Logs")
    } else {
        home().join("Library/Logs/Jarvis")
    }
}

pub fn config_path() -> PathBuf {
    std::env::var_os("JARVIS_CONFIG")
        .map(PathBuf::from)
        .unwrap_or_else(|| support_dir().join("config.toml"))
}

/// The `agent/` directory (uv project). JARVIS_AGENT_DIR overrides; otherwise the
/// repo checkout this binary was built from, then next to the executable.
pub fn agent_dir() -> PathBuf {
    if let Some(d) = std::env::var_os("JARVIS_AGENT_DIR") {
        return PathBuf::from(d);
    }
    let repo = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../agent");
    if repo.join("pyproject.toml").exists() {
        return repo.canonicalize().unwrap_or(repo);
    }
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.join("agent")))
        .unwrap_or(repo)
}

/// The `modules/` directory with manifest.toml files.
pub fn modules_dir() -> PathBuf {
    agent_dir().join("../modules")
}

/// Find the `uv` executable: PATH first, then its usual install locations
/// (GUI apps on macOS do not inherit the shell's PATH).
pub fn uv_path() -> PathBuf {
    let exe = if cfg!(windows) { "uv.exe" } else { "uv" };
    if let Some(paths) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&paths) {
            let p = dir.join(exe);
            if p.is_file() {
                return p;
            }
        }
    }
    let candidates = [
        home().join(".local/bin").join(exe),
        home().join(".cargo/bin").join(exe),
        PathBuf::from("/opt/homebrew/bin/uv"),
        PathBuf::from("/usr/local/bin/uv"),
    ];
    candidates
        .into_iter()
        .find(|p| p.is_file())
        .unwrap_or_else(|| PathBuf::from(exe))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_are_per_os() {
        if cfg!(windows) {
            assert!(support_dir().ends_with("Jarvis"));
            assert!(log_dir().ends_with("Jarvis/Logs") || log_dir().ends_with("Jarvis\\Logs"));
        } else {
            assert!(support_dir().ends_with("Library/Application Support/Jarvis"));
            assert!(log_dir().ends_with("Library/Logs/Jarvis"));
        }
        assert!(config_path().ends_with("config.toml") || std::env::var_os("JARVIS_CONFIG").is_some());
    }

    #[test]
    fn repo_agent_dir_is_found() {
        assert!(agent_dir().join("pyproject.toml").exists());
    }
}
