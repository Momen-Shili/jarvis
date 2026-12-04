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

fn exe_dir() -> Option<PathBuf> {
    std::env::current_exe().ok().and_then(|p| p.parent().map(Path::to_path_buf))
}

/// Where an installed copy keeps the agent: next to the exe (Windows installer)
/// or in Contents/Resources (macOS .app).
fn bundled_agent_dir() -> Option<PathBuf> {
    let exe = exe_dir()?;
    [exe.join("agent"), exe.join("../Resources/agent")]
        .into_iter()
        .find(|d| d.join("pyproject.toml").is_file())
}

/// True when running from an installer build rather than a repo checkout.
pub fn is_bundled() -> bool {
    std::env::var_os("JARVIS_AGENT_DIR").is_none() && bundled_agent_dir().is_some()
}

/// The `agent/` directory (uv project). JARVIS_AGENT_DIR overrides; then the
/// installed copy next to the executable; then the repo checkout this binary was built from.
pub fn agent_dir() -> PathBuf {
    if let Some(d) = std::env::var_os("JARVIS_AGENT_DIR") {
        return PathBuf::from(d);
    }
    if let Some(d) = bundled_agent_dir() {
        return d;
    }
    let repo = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../agent");
    repo.canonicalize().unwrap_or(repo)
}

/// Installed builds keep the Python runtime, venv and uv cache here so the
/// install folder stays read-only and the uninstaller can remove it in one go.
/// Windows: %LOCALAPPDATA%\Jarvis\runtime, macOS: ~/Library/Application Support/Jarvis/runtime
pub fn runtime_dir() -> PathBuf {
    if cfg!(windows) {
        log_dir().parent().map(|p| p.join("runtime")).unwrap_or_else(|| support_dir().join("runtime"))
    } else {
        support_dir().join("runtime")
    }
}

/// The `modules/` directory with manifest.toml files.
pub fn modules_dir() -> PathBuf {
    agent_dir().join("../modules")
}

/// Find the `uv` executable: the bundled copy, then PATH, then its usual install locations
/// (GUI apps on macOS do not inherit the shell's PATH).
pub fn uv_path() -> PathBuf {
    let exe = if cfg!(windows) { "uv.exe" } else { "uv" };
    // the installer ships uv.exe next to jarvis.exe
    if let Some(p) = exe_dir().map(|d| d.join(exe)).filter(|p| p.is_file()) {
        return p;
    }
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
        assert!(!is_bundled());
        assert!(runtime_dir().ends_with("runtime"));
    }
}
