//! Kill switch pieces that must work even if the agent is hung:
//! - kill the agent's whole process tree (uv -> python),
//! - release every modifier key and mouse button it may have left pressed,
//! - watch for the user pressing Esc twice (ignoring Jarvis's own injected keys).

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

/// Same tag the Python agent puts on every synthetic event.
pub const JARVIS_EVENT_TAG: i64 = 0x4A41_5256;
pub const DOUBLE_ESC_MS: u64 = 600;

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

/// Detects two Esc presses within DOUBLE_ESC_MS. OS-independent logic.
pub struct DoubleEsc {
    last: AtomicU64,
}

impl DoubleEsc {
    pub fn new() -> Self {
        Self { last: AtomicU64::new(0) }
    }

    /// Feed one physical Esc key-down; returns true on the second press in time.
    pub fn press_at(&self, t_ms: u64) -> bool {
        let prev = self.last.swap(t_ms, Ordering::SeqCst);
        if prev != 0 && t_ms.saturating_sub(prev) <= DOUBLE_ESC_MS {
            self.last.store(0, Ordering::SeqCst);
            return true;
        }
        false
    }

    pub fn press(&self) -> bool {
        self.press_at(now_ms())
    }
}

impl Default for DoubleEsc {
    fn default() -> Self {
        Self::new()
    }
}

// --------------------------------------------------------------------------- //
// Process tree
// --------------------------------------------------------------------------- //

/// Kill `pid` and all its descendants. On Unix the agent is started in its own
/// process group (pgid == pid), so one killpg reaches uv and python.
pub fn kill_tree(pid: u32) {
    #[cfg(unix)]
    unsafe {
        libc::killpg(pid as libc::pid_t, libc::SIGKILL);
        libc::kill(pid as libc::pid_t, libc::SIGKILL);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = std::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .creation_flags(0x0800_0000) // CREATE_NO_WINDOW
            .status();
    }
}

// --------------------------------------------------------------------------- //
// Stuck input release
// --------------------------------------------------------------------------- //

#[cfg(target_os = "macos")]
pub fn release_stuck_input() {
    use core_graphics::event::{CGEvent, CGEventTapLocation, CGEventType, CGMouseButton, EventField};
    use core_graphics::event_source::{CGEventSource, CGEventSourceStateID};
    use core_graphics::geometry::CGPoint;

    // Command, Shift, Option, Control (left + right), Fn
    const MODIFIER_KEYCODES: [u16; 9] = [55, 54, 56, 60, 58, 61, 59, 62, 63];
    let src = || CGEventSource::new(CGEventSourceStateID::HIDSystemState);
    for code in MODIFIER_KEYCODES {
        if let Ok(s) = src() {
            if let Ok(ev) = CGEvent::new_keyboard_event(s, code, false) {
                ev.set_integer_value_field(EventField::EVENT_SOURCE_USER_DATA, JARVIS_EVENT_TAG);
                ev.post(CGEventTapLocation::HID);
            }
        }
    }
    let pos = src()
        .ok()
        .and_then(|s| CGEvent::new(s).ok())
        .map(|e| e.location())
        .unwrap_or(CGPoint::new(0.0, 0.0));
    for (ty, btn) in [
        (CGEventType::LeftMouseUp, CGMouseButton::Left),
        (CGEventType::RightMouseUp, CGMouseButton::Right),
        (CGEventType::OtherMouseUp, CGMouseButton::Center),
    ] {
        if let Ok(s) = src() {
            if let Ok(ev) = CGEvent::new_mouse_event(s, ty, pos, btn) {
                ev.set_integer_value_field(EventField::EVENT_SOURCE_USER_DATA, JARVIS_EVENT_TAG);
                ev.post(CGEventTapLocation::HID);
            }
        }
    }
}

#[cfg(windows)]
pub fn release_stuck_input() {
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::*;

    const KEYS: [u16; 11] = [0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C, 0x10, 0x11, 0x12];
    const EXTENDED: [u16; 4] = [0xA3, 0xA5, 0x5B, 0x5C];
    let mut inputs: Vec<INPUT> = Vec::new();
    for vk in KEYS {
        let mut flags = KEYEVENTF_KEYUP;
        if EXTENDED.contains(&vk) {
            flags |= KEYEVENTF_EXTENDEDKEY;
        }
        inputs.push(INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT { wVk: vk, wScan: 0, dwFlags: flags, time: 0, dwExtraInfo: JARVIS_EVENT_TAG as usize },
            },
        });
    }
    for flag in [MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_MIDDLEUP] {
        inputs.push(INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT { dx: 0, dy: 0, mouseData: 0, dwFlags: flag, time: 0, dwExtraInfo: JARVIS_EVENT_TAG as usize },
            },
        });
    }
    unsafe {
        SendInput(inputs.len() as u32, inputs.as_ptr(), std::mem::size_of::<INPUT>() as i32);
    }
}

#[cfg(not(any(target_os = "macos", windows)))]
pub fn release_stuck_input() {}

// --------------------------------------------------------------------------- //
// Esc-twice watcher
// --------------------------------------------------------------------------- //

/// Starts a background thread with a global keyboard listener. `armed` gates it
/// (only while a task runs); `on_trigger` fires on Esc-Esc. Returns false if the
/// OS refused the hook (macOS: Jarvis needs Accessibility/Input Monitoring).
pub fn spawn_esc_watcher(armed: Arc<AtomicBool>, on_trigger: Arc<dyn Fn() + Send + Sync>) -> bool {
    let (tx, rx) = std::sync::mpsc::channel::<bool>();
    std::thread::Builder::new()
        .name("jarvis-esc-watch".into())
        .spawn(move || run_watcher(armed, on_trigger, tx))
        .ok();
    rx.recv_timeout(std::time::Duration::from_secs(2)).unwrap_or(false)
}

#[cfg(target_os = "macos")]
fn run_watcher(armed: Arc<AtomicBool>, on_trigger: Arc<dyn Fn() + Send + Sync>, ready: std::sync::mpsc::Sender<bool>) {
    use core_foundation::runloop::CFRunLoop;
    use core_graphics::event::{
        CGEventTap, CGEventTapLocation, CGEventTapOptions, CGEventTapPlacement, CGEventType, CallbackResult, EventField,
    };
    const ESC: i64 = 53;
    let det = DoubleEsc::new();
    let res = CGEventTap::with_enabled(
        CGEventTapLocation::HID,
        CGEventTapPlacement::HeadInsertEventTap,
        CGEventTapOptions::ListenOnly,
        vec![CGEventType::KeyDown],
        move |_proxy, _ty, ev| {
            if armed.load(Ordering::SeqCst)
                && ev.get_integer_value_field(EventField::KEYBOARD_EVENT_KEYCODE) == ESC
                && ev.get_integer_value_field(EventField::EVENT_SOURCE_USER_DATA) != JARVIS_EVENT_TAG
                && ev.get_integer_value_field(EventField::KEYBOARD_EVENT_AUTOREPEAT) == 0
                && det.press()
            {
                on_trigger();
            }
            CallbackResult::Keep
        },
        || {
            let _ = ready.send(true);
            CFRunLoop::run_current();
        },
    );
    if res.is_err() {
        log::warn!("Esc-twice watcher unavailable: grant Jarvis Accessibility / Input Monitoring");
        let _ = ready.send(false);
    }
}

#[cfg(windows)]
mod win_hook {
    use super::*;
    use std::sync::OnceLock;
    use windows_sys::Win32::Foundation::{LPARAM, LRESULT, WPARAM};
    use windows_sys::Win32::UI::WindowsAndMessaging::*;

    pub struct HookState {
        pub armed: Arc<AtomicBool>,
        pub on_trigger: Arc<dyn Fn() + Send + Sync>,
        pub det: DoubleEsc,
    }
    pub static STATE: OnceLock<HookState> = OnceLock::new();
    const VK_ESCAPE: u32 = 0x1B;
    const LLKHF_INJECTED: u32 = 0x10;

    pub unsafe extern "system" fn proc(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        if code >= 0 && (wparam as u32 == WM_KEYDOWN || wparam as u32 == WM_SYSKEYDOWN) {
            let kb = unsafe { &*(lparam as *const KBDLLHOOKSTRUCT) };
            if let Some(st) = STATE.get() {
                if kb.vkCode == VK_ESCAPE
                    && kb.flags & LLKHF_INJECTED == 0
                    && st.armed.load(Ordering::SeqCst)
                    && st.det.press()
                {
                    let cb = st.on_trigger.clone();
                    std::thread::spawn(move || cb()); // never block the hook
                }
            }
        }
        unsafe { CallNextHookEx(std::ptr::null_mut(), code, wparam, lparam) }
    }
}

#[cfg(windows)]
fn run_watcher(armed: Arc<AtomicBool>, on_trigger: Arc<dyn Fn() + Send + Sync>, ready: std::sync::mpsc::Sender<bool>) {
    use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows_sys::Win32::UI::WindowsAndMessaging::*;

    let _ = win_hook::STATE.set(win_hook::HookState { armed, on_trigger, det: DoubleEsc::new() });
    unsafe {
        let hook = SetWindowsHookExW(WH_KEYBOARD_LL, Some(win_hook::proc), GetModuleHandleW(std::ptr::null()), 0);
        if hook.is_null() {
            let _ = ready.send(false);
            return;
        }
        let _ = ready.send(true);
        let mut msg: MSG = std::mem::zeroed();
        while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        UnhookWindowsHookEx(hook);
    }
}

#[cfg(not(any(target_os = "macos", windows)))]
fn run_watcher(_: Arc<AtomicBool>, _: Arc<dyn Fn() + Send + Sync>, ready: std::sync::mpsc::Sender<bool>) {
    let _ = ready.send(false);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn double_esc_timing() {
        let d = DoubleEsc::new();
        assert!(!d.press_at(1000));
        assert!(!d.press_at(2000)); // too slow: becomes the new first press
        assert!(d.press_at(2400));
        assert!(!d.press_at(2500)); // reset after a trigger
        assert!(d.press_at(2900));
    }
}
