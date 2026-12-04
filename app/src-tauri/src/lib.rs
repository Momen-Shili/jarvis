//! Jarvis control center: supervises the Python agent, owns config and secrets,
//! the kill switch, tray, global hotkeys and the dashboard / command bar windows.

pub mod config;
pub mod killswitch;
pub mod paths;
pub mod protocol;
pub mod supervisor;

use serde::Serialize;
use serde_json::{Value, json};
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;
use supervisor::{Supervisor, SupervisorInfo};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager, WindowEvent};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

pub const DEFAULT_COMMAND_BAR_HOTKEY: &str = "CommandOrControl+Shift+Space";
pub const DEFAULT_PUSH_TO_TALK_HOTKEY: &str = "CommandOrControl+Shift+J";
pub const DEFAULT_KILL_HOTKEY: &str = "CommandOrControl+Alt+K";

struct AppSink(AppHandle);

impl supervisor::Sink for AppSink {
    fn agent_event(&self, event: &Value) {
        let _ = self.0.emit("agent-event", event);
        if event.get("type").and_then(Value::as_str) == Some("approval_request") {
            // Make sure the human sees approval requests.
            if let Some(w) = self.0.get_webview_window("main") {
                let _ = w.show();
                let _ = w.set_focus();
            }
        }
    }
    fn status(&self, info: &SupervisorInfo) {
        let _ = self.0.emit("supervisor-status", info);
        if let Some(tray) = self.0.tray_by_id("jarvis-tray") {
            let _ = tray.set_tooltip(Some(format!("Jarvis — {}", info.agent_state)));
        }
    }
}

struct AppState {
    sup: Supervisor,
    esc_watcher_ok: bool,
}

fn timeout_for(method: &str) -> Duration {
    Duration::from_secs(match method {
        "check_brain" | "check_setup" | "voice_stop" => 180,
        "start_task" | "list_models" => 60,
        "system_info" | "ollama_start" | "ollama_status" => 40,
        _ => 15,
    })
}

#[derive(Serialize)]
struct AppInfo {
    version: &'static str,
    developer: &'static str,
    bundled: bool,
    os: &'static str,
    support_dir: String,
    log_dir: String,
    config_path: String,
    agent_dir: String,
    hotkeys: Value,
    esc_watcher: bool,
}

fn hotkeys(cfg: &Value) -> (String, String, String) {
    let h = cfg.get("hotkeys").cloned().unwrap_or(Value::Null);
    let get = |k: &str, d: &str| h.get(k).and_then(Value::as_str).unwrap_or(d).to_string();
    (
        get("command_bar", DEFAULT_COMMAND_BAR_HOTKEY),
        get("push_to_talk", DEFAULT_PUSH_TO_TALK_HOTKEY),
        get("kill", DEFAULT_KILL_HOTKEY),
    )
}

#[tauri::command]
fn app_info(state: tauri::State<'_, AppState>) -> AppInfo {
    let cfg = config::read(&paths::config_path()).unwrap_or(Value::Null);
    let (bar, ptt, kill) = hotkeys(&cfg);
    AppInfo {
        version: env!("CARGO_PKG_VERSION"),
        developer: env!("CARGO_PKG_AUTHORS"),
        bundled: paths::is_bundled(),
        os: if cfg!(windows) { "windows" } else if cfg!(target_os = "macos") { "macos" } else { "other" },
        support_dir: paths::support_dir().display().to_string(),
        log_dir: paths::log_dir().display().to_string(),
        config_path: paths::config_path().display().to_string(),
        agent_dir: paths::agent_dir().display().to_string(),
        hotkeys: json!({"command_bar": bar, "push_to_talk": ptt, "kill": kill, "kill_double_esc": true}),
        esc_watcher: state.esc_watcher_ok,
    }
}

#[tauri::command]
fn supervisor_status(state: tauri::State<'_, AppState>) -> SupervisorInfo {
    state.sup.info()
}

#[tauri::command]
async fn agent_call(state: tauri::State<'_, AppState>, method: String, params: Option<Value>) -> Result<Value, String> {
    let sup = state.sup.clone();
    let params = params.unwrap_or_else(|| json!({}));
    tauri::async_runtime::spawn_blocking(move || sup.call(&method, params, timeout_for(&method)))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn restart_agent(state: tauri::State<'_, AppState>) -> Result<(), String> {
    let sup = state.sup.clone();
    tauri::async_runtime::spawn_blocking(move || sup.kill_switch(true)).await.map_err(|e| e.to_string())
}

#[tauri::command]
async fn kill_switch(state: tauri::State<'_, AppState>) -> Result<(), String> {
    let sup = state.sup.clone();
    tauri::async_runtime::spawn_blocking(move || sup.kill_switch(true)).await.map_err(|e| e.to_string())
}

#[tauri::command]
fn get_config_file() -> Result<Value, String> {
    config::read(&paths::config_path())
}

/// Persist a partial config and push it to the running agent.
#[tauri::command]
async fn save_config(state: tauri::State<'_, AppState>, patch: Value) -> Result<Value, String> {
    let merged = config::update(&paths::config_path(), &patch)?;
    let sup = state.sup.clone();
    let agent_patch = patch.clone();
    let _ = tauri::async_runtime::spawn_blocking(move || {
        sup.call("set_config", json!({"patch": agent_patch}), Duration::from_secs(10))
    })
    .await;
    Ok(merged)
}

#[tauri::command]
async fn set_secret(state: tauri::State<'_, AppState>, name: String, value: String) -> Result<(), String> {
    config::set_secret(&name, &value)?;
    // Secrets reach the agent through its environment: restart it (only when idle).
    let sup = state.sup.clone();
    if !sup.task_active.load(Ordering::SeqCst) {
        tauri::async_runtime::spawn_blocking(move || sup.kill_switch(true)).await.map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn has_secret(name: String) -> bool {
    config::has_secret(&name)
}

#[tauri::command]
fn get_autostart(app: AppHandle) -> Result<bool, String> {
    app.autolaunch().is_enabled().map_err(|e| e.to_string())
}

#[tauri::command]
fn set_autostart(app: AppHandle, enabled: bool) -> Result<(), String> {
    let al = app.autolaunch();
    if enabled { al.enable() } else { al.disable() }.map_err(|e| e.to_string())
}

#[tauri::command]
fn open_logs() -> Result<(), String> {
    let dir = paths::log_dir();
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let opener = if cfg!(windows) { "explorer" } else { "open" };
    std::process::Command::new(opener).arg(&dir).spawn().map(|_| ()).map_err(|e| e.to_string())
}

#[tauri::command]
fn show_main(app: AppHandle) {
    show_window(&app, "main");
}

#[tauri::command]
fn hide_command_bar(app: AppHandle) {
    if let Some(w) = app.get_webview_window("commandbar") {
        let _ = w.hide();
    }
}

fn show_window(app: &AppHandle, label: &str) {
    if let Some(w) = app.get_webview_window(label) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

fn toggle_command_bar(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("commandbar") {
        if w.is_visible().unwrap_or(false) {
            let _ = w.hide();
        } else {
            let _ = w.center();
            let _ = w.show();
            let _ = w.set_focus();
            let _ = app.emit_to("commandbar", "commandbar-open", ());
        }
    }
}

fn fire_kill(app: &AppHandle) {
    let sup = app.state::<AppState>().sup.clone();
    let _ = app.emit("kill-switch", ());
    std::thread::spawn(move || sup.kill_switch(true));
    show_window(app, "main");
}

fn register_hotkeys(app: &AppHandle) -> Result<(), String> {
    let cfg = config::read(&paths::config_path()).unwrap_or(Value::Null);
    let (bar, ptt, kill) = hotkeys(&cfg);
    let gs = app.global_shortcut();
    let parse = |s: &str| s.parse::<Shortcut>().map_err(|e| format!("bad hotkey {s:?}: {e}"));
    gs.on_shortcut(parse(&bar)?, |app, _s, ev| {
        if ev.state() == ShortcutState::Pressed {
            toggle_command_bar(app);
        }
    })
    .map_err(|e| e.to_string())?;
    gs.on_shortcut(parse(&kill)?, |app, _s, ev| {
        if ev.state() == ShortcutState::Pressed {
            fire_kill(app);
        }
    })
    .map_err(|e| e.to_string())?;
    gs.on_shortcut(parse(&ptt)?, |app, _s, ev| {
        let sup = app.state::<AppState>().sup.clone();
        let handle = app.clone();
        match ev.state() {
            ShortcutState::Pressed => {
                std::thread::spawn(move || {
                    if let Err(e) = sup.call("voice_start", json!({}), Duration::from_secs(10)) {
                        let _ = handle.emit("agent-event", json!({"type": "notice", "message": format!("Voice: {e}")}));
                    } else {
                        let _ = handle.emit("voice-recording", true);
                    }
                });
            }
            ShortcutState::Released => {
                std::thread::spawn(move || {
                    let _ = handle.emit("voice-recording", false);
                    let _ = sup.call("voice_stop", json!({"run": true}), Duration::from_secs(180));
                });
            }
        }
    })
    .map_err(|e| e.to_string())?;
    Ok(())
}

fn build_tray(app: &AppHandle) -> tauri::Result<()> {
    let show = MenuItem::with_id(app, "show", "Open dashboard", true, None::<&str>)?;
    let bar = MenuItem::with_id(app, "bar", "Command bar…", true, None::<&str>)?;
    let pause = MenuItem::with_id(app, "pause", "Pause task", true, None::<&str>)?;
    let resume = MenuItem::with_id(app, "resume", "Resume task", true, None::<&str>)?;
    let kill = MenuItem::with_id(app, "kill", "STOP (kill switch)", true, None::<&str>)?;
    let restart = MenuItem::with_id(app, "restart", "Restart agent", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit Jarvis", true, None::<&str>)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let sep2 = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&show, &bar, &sep, &pause, &resume, &kill, &sep2, &restart, &quit])?;
    let mut builder = TrayIconBuilder::with_id("jarvis-tray")
        .tooltip("Jarvis")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(|app, event| {
            let sup = app.state::<AppState>().sup.clone();
            match event.id.as_ref() {
                "show" => show_window(app, "main"),
                "bar" => toggle_command_bar(app),
                "pause" => {
                    std::thread::spawn(move || sup.call("pause", json!({}), Duration::from_secs(5)));
                }
                "resume" => {
                    std::thread::spawn(move || sup.call("resume", json!({}), Duration::from_secs(5)));
                }
                "kill" => fire_kill(app),
                "restart" => {
                    std::thread::spawn(move || sup.kill_switch(true));
                }
                "quit" => {
                    sup.shutdown();
                    app.exit(0);
                }
                _ => {}
            }
        });
    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_autostart::init(tauri_plugin_autostart::MacosLauncher::LaunchAgent, Some(vec!["--hidden"])))
        .setup(|app| {
            let handle = app.handle().clone();
            let sup = Supervisor::new(Arc::new(AppSink(handle.clone())), Arc::new(supervisor::default_command));

            let kill_handle = handle.clone();
            let esc_ok = killswitch::spawn_esc_watcher(
                sup.task_active.clone(),
                Arc::new(move || fire_kill(&kill_handle)),
            );
            app.manage(AppState { sup: sup.clone(), esc_watcher_ok: esc_ok });

            if let Err(e) = sup.start() {
                log::error!("{e}");
            }
            build_tray(&handle)?;
            if let Err(e) = register_hotkeys(&handle) {
                log::error!("hotkeys: {e}");
                let _ = handle.emit("agent-event", json!({"type": "notice", "message": e}));
            }
            if std::env::args().any(|a| a == "--hidden") {
                if let Some(w) = app.get_webview_window("main") {
                    let _ = w.hide();
                }
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            match event {
                // Closing the dashboard keeps Jarvis in the tray.
                WindowEvent::CloseRequested { api, .. } => {
                    api.prevent_close();
                    let _ = window.hide();
                }
                WindowEvent::Focused(false) if window.label() == "commandbar" => {
                    let _ = window.hide();
                }
                _ => {}
            }
        })
        .invoke_handler(tauri::generate_handler![
            app_info,
            supervisor_status,
            agent_call,
            restart_agent,
            kill_switch,
            get_config_file,
            save_config,
            set_secret,
            has_secret,
            get_autostart,
            set_autostart,
            open_logs,
            show_main,
            hide_command_bar
        ])
        .build(tauri::generate_context!())
        .expect("error while building Jarvis")
        .run(|app, event| {
            if let tauri::RunEvent::ExitRequested { .. } = event {
                app.state::<AppState>().sup.shutdown();
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_hotkeys_parse() {
        for h in [DEFAULT_COMMAND_BAR_HOTKEY, DEFAULT_PUSH_TO_TALK_HOTKEY, DEFAULT_KILL_HOTKEY] {
            assert!(h.parse::<Shortcut>().is_ok(), "{h}");
        }
        let (bar, _, kill) = hotkeys(&json!({"hotkeys": {"kill": "Alt+F12"}}));
        assert_eq!(bar, DEFAULT_COMMAND_BAR_HOTKEY);
        assert_eq!(kill, "Alt+F12");
    }

    #[test]
    fn protocol_tables_match_schema() {
        let schema: Value = serde_json::from_str(include_str!("../../../protocol/schema.json")).unwrap();
        let methods: Vec<&str> = schema["methods"].as_object().unwrap().keys().map(|s| s.as_str()).collect();
        for m in &methods {
            assert!(protocol::is_method(m), "{m}");
        }
        assert_eq!(protocol::METHODS.len(), methods.len());
    }
}
