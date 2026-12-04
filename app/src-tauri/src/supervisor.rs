//! Supervises the Python agent (`uv run jarvis-server`): spawn, JSON-RPC over
//! stdin/stdout, event forwarding to the UI, restart with backoff, crash reasons,
//! and the hard kill used by the kill switch.

use serde::Serialize;
use serde_json::{Value, json};
use std::collections::{HashMap, VecDeque};
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Sender, channel};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use crate::{config, killswitch, paths, protocol};

const STDERR_TAIL: usize = 60;
const MAX_BACKOFF_S: u64 = 30;
const HEALTHY_AFTER: Duration = Duration::from_secs(60);

#[derive(Clone, Serialize, Debug, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Starting,
    Running,
    Crashed,
    Stopped,
}

#[derive(Clone, Serialize, Debug)]
pub struct SupervisorInfo {
    pub status: Status,
    pub pid: Option<u32>,
    pub restarts: u32,
    pub reason: String,
    pub agent_state: String,
    pub command: String,
}

/// Where events and status changes go (the Tauri app in production, a Vec in tests).
pub trait Sink: Send + Sync + 'static {
    fn agent_event(&self, event: &Value);
    fn status(&self, info: &SupervisorInfo);
}

struct Inner {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    pending: HashMap<u64, Sender<Result<Value, String>>>,
    info: SupervisorInfo,
    stderr_tail: VecDeque<String>,
    generation: u64,
}

#[derive(Clone)]
pub struct Supervisor {
    inner: Arc<Mutex<Inner>>,
    next_id: Arc<AtomicU64>,
    sink: Arc<dyn Sink>,
    shutting_down: Arc<AtomicBool>,
    /// true while a task runs (arms the Esc-twice kill switch)
    pub task_active: Arc<AtomicBool>,
    command: Arc<dyn Fn() -> Command + Send + Sync>,
}

pub fn default_command() -> Command {
    let agent = paths::agent_dir();
    let mut cmd = Command::new(paths::uv_path());
    cmd.arg("run");
    if paths::is_bundled() {
        // Installed build: locked deps, no dev group, everything under runtime_dir
        // (a uv-managed CPython is downloaded on the first start if none is there).
        let rt = paths::runtime_dir();
        cmd.args(["--frozen", "--no-dev"])
            .env("UV_PROJECT_ENVIRONMENT", rt.join("agent-env"))
            .env("UV_PYTHON_INSTALL_DIR", rt.join("python"))
            .env("UV_CACHE_DIR", rt.join("uv-cache"))
            .env("UV_PYTHON_PREFERENCE", "only-managed");
    } else {
        cmd.arg("--quiet");
    }
    cmd.arg("--project")
        .arg(&agent)
        .arg("jarvis-server")
        .current_dir(&agent)
        .env("JARVIS_CONFIG", paths::config_path())
        .env("JARVIS_MODULES_DIR", paths::modules_dir())
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONIOENCODING", "utf-8");
    for (k, v) in config::secret_env() {
        cmd.env(k, v);
    }
    cmd
}

impl Supervisor {
    pub fn new(sink: Arc<dyn Sink>, command: Arc<dyn Fn() -> Command + Send + Sync>) -> Self {
        Self {
            inner: Arc::new(Mutex::new(Inner {
                child: None,
                stdin: None,
                pending: HashMap::new(),
                info: SupervisorInfo {
                    status: Status::Stopped,
                    pid: None,
                    restarts: 0,
                    reason: String::new(),
                    agent_state: "offline".into(),
                    command: String::new(),
                },
                stderr_tail: VecDeque::new(),
                generation: 0,
            })),
            next_id: Arc::new(AtomicU64::new(1)),
            sink,
            shutting_down: Arc::new(AtomicBool::new(false)),
            task_active: Arc::new(AtomicBool::new(false)),
            command,
        }
    }

    pub fn info(&self) -> SupervisorInfo {
        self.inner.lock().unwrap().info.clone()
    }

    fn set_status(&self, status: Status, reason: &str) {
        let info = {
            let mut g = self.inner.lock().unwrap();
            g.info.status = status;
            g.info.reason = reason.to_string();
            g.info.clone()
        };
        self.sink.status(&info);
    }

    /// Spawn the agent if it is not running. Returns the new pid.
    pub fn start(&self) -> Result<u32, String> {
        self.shutting_down.store(false, Ordering::SeqCst);
        let mut cmd = (self.command)();
        let desc = format!("{:?}", cmd);
        cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            cmd.process_group(0); // own group so the kill switch reaches uv + python
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let gen_id;
        {
            let mut g = self.inner.lock().unwrap();
            if g.child.is_some() {
                return g.info.pid.ok_or_else(|| "already running".to_string());
            }
            g.generation += 1;
            gen_id = g.generation;
            g.info.command = desc.clone();
            g.info.status = Status::Starting;
            g.stderr_tail.clear();
        }
        self.sink.status(&self.info());
        let mut child = cmd.spawn().map_err(|e| {
            let msg = format!("could not start the agent ({e}). Is uv installed? Command: {desc}");
            self.set_status(Status::Crashed, &msg);
            msg
        })?;
        let pid = child.id();
        let stdout = child.stdout.take().unwrap();
        let stderr = child.stderr.take().unwrap();
        let stdin = child.stdin.take();
        {
            let mut g = self.inner.lock().unwrap();
            g.child = Some(child);
            g.stdin = stdin;
            g.info.pid = Some(pid);
        }

        let me = self.clone();
        std::thread::Builder::new()
            .name("agent-stderr".into())
            .spawn(move || {
                for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                    log::debug!("agent: {line}");
                    let starting_info = {
                        let mut g = me.inner.lock().unwrap();
                        // While starting (first run: uv downloads Python and installs
                        // packages), show progress in the dashboard.
                        let starting = g.info.status == Status::Starting && !line.trim().is_empty();
                        if starting {
                            g.info.reason = line.trim().chars().take(160).collect();
                        }
                        g.stderr_tail.push_back(line);
                        while g.stderr_tail.len() > STDERR_TAIL {
                            g.stderr_tail.pop_front();
                        }
                        starting.then(|| g.info.clone())
                    };
                    if let Some(info) = starting_info {
                        me.sink.status(&info);
                    }
                }
            })
            .map_err(|e| e.to_string())?;

        let me = self.clone();
        std::thread::Builder::new()
            .name("agent-stdout".into())
            .spawn(move || {
                let started = Instant::now();
                for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                    me.handle_line(&line);
                }
                me.on_exit(gen_id, started);
            })
            .map_err(|e| e.to_string())?;
        Ok(pid)
    }

    fn handle_line(&self, line: &str) {
        let Ok(msg) = serde_json::from_str::<Value>(line) else {
            log::warn!("agent wrote non-JSON to stdout: {line}");
            return;
        };
        if msg.get("method").and_then(Value::as_str) == Some("event") {
            let ev = msg.get("params").cloned().unwrap_or(Value::Null);
            match ev.get("type").and_then(Value::as_str) {
                Some("ready") => {
                    self.set_status(Status::Running, "");
                    let mut g = self.inner.lock().unwrap();
                    g.info.agent_state = "idle".into();
                }
                Some("state_changed") => {
                    let state = ev.get("state").and_then(Value::as_str).unwrap_or("idle").to_string();
                    self.task_active.store(state != "idle", Ordering::SeqCst);
                    let info = {
                        let mut g = self.inner.lock().unwrap();
                        g.info.agent_state = state;
                        g.info.clone()
                    };
                    self.sink.status(&info);
                }
                _ => {}
            }
            self.sink.agent_event(&ev);
            return;
        }
        if let Some(id) = msg.get("id").and_then(Value::as_u64) {
            let tx = self.inner.lock().unwrap().pending.remove(&id);
            if let Some(tx) = tx {
                let res = match msg.get("error") {
                    Some(err) => Err(err.get("message").and_then(Value::as_str).unwrap_or("agent error").to_string()),
                    None => Ok(msg.get("result").cloned().unwrap_or(Value::Null)),
                };
                let _ = tx.send(res);
            }
        }
    }

    fn on_exit(&self, gen_id: u64, started: Instant) {
        let (code, tail, restarts) = {
            let mut g = self.inner.lock().unwrap();
            if g.generation != gen_id {
                return; // an older child; a newer one is already running
            }
            let code = g.child.take().and_then(|mut c| c.wait().ok()).and_then(|s| s.code());
            g.stdin = None;
            g.info.pid = None;
            g.info.agent_state = "offline".into();
            for (_, tx) in g.pending.drain() {
                let _ = tx.send(Err("the agent exited".into()));
            }
            let tail: Vec<String> = g.stderr_tail.iter().cloned().collect();
            if started.elapsed() > HEALTHY_AFTER {
                g.info.restarts = 0;
            }
            (code, tail, g.info.restarts)
        };
        self.task_active.store(false, Ordering::SeqCst);
        if self.shutting_down.load(Ordering::SeqCst) {
            self.set_status(Status::Stopped, "");
            return;
        }
        let reason = crash_reason(code, &tail);
        self.set_status(Status::Crashed, &reason);
        let delay = backoff(restarts);
        let me = self.clone();
        std::thread::spawn(move || {
            std::thread::sleep(delay);
            if me.shutting_down.load(Ordering::SeqCst) {
                return;
            }
            me.inner.lock().unwrap().info.restarts += 1;
            if let Err(e) = me.start() {
                log::error!("restart failed: {e}");
            }
        });
    }

    /// JSON-RPC call; blocks up to `timeout`.
    pub fn call(&self, method: &str, params: Value, timeout: Duration) -> Result<Value, String> {
        if !protocol::is_method(method) {
            return Err(format!("unknown agent method {method}"));
        }
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = channel();
        {
            let mut g = self.inner.lock().unwrap();
            let Some(stdin) = g.stdin.as_mut() else {
                return Err("the agent is not running".into());
            };
            let line = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}).to_string();
            stdin
                .write_all(line.as_bytes())
                .and_then(|_| stdin.write_all(b"\n"))
                .and_then(|_| stdin.flush())
                .map_err(|e| format!("write to agent failed: {e}"))?;
            g.pending.insert(id, tx);
        }
        match rx.recv_timeout(timeout) {
            Ok(r) => r,
            Err(_) => {
                self.inner.lock().unwrap().pending.remove(&id);
                Err(format!("the agent did not answer {method} within {}s", timeout.as_secs()))
            }
        }
    }

    /// Hard stop: ask nicely for 300 ms, then kill the tree and release stuck input.
    /// The agent is restarted (idle) afterwards unless `restart` is false.
    pub fn kill_switch(&self, restart: bool) {
        let _ = self.call("stop", json!({}), Duration::from_millis(300));
        self.shutting_down.store(true, Ordering::SeqCst);
        let pid = self.inner.lock().unwrap().info.pid;
        if let Some(pid) = pid {
            killswitch::kill_tree(pid);
        }
        if !cfg!(test) {
            killswitch::release_stuck_input(); // never inject real input from unit tests
        }
        self.task_active.store(false, Ordering::SeqCst);
        // Wait for the reader thread to notice the exit.
        for _ in 0..50 {
            if self.inner.lock().unwrap().child.is_none() {
                break;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        {
            let mut g = self.inner.lock().unwrap();
            if let Some(mut c) = g.child.take() {
                let _ = c.kill();
                let _ = c.wait();
            }
            g.stdin = None;
            g.info.pid = None;
            g.info.agent_state = "offline".into();
            g.generation += 1;
        }
        self.set_status(Status::Stopped, "kill switch");
        if restart {
            let _ = self.start();
        }
    }

    /// Graceful shutdown on app exit.
    pub fn shutdown(&self) {
        let _ = self.call("shutdown", json!({}), Duration::from_millis(800));
        self.kill_switch(false);
    }
}

pub fn backoff(restarts: u32) -> Duration {
    Duration::from_secs((1u64 << restarts.min(5)).min(MAX_BACKOFF_S))
}

pub fn crash_reason(code: Option<i32>, stderr_tail: &[String]) -> String {
    let last_error = stderr_tail
        .iter()
        .rev()
        .find(|l| {
            let t = l.trim_start();
            t.contains("Error") || t.contains("error:") || t.starts_with("Traceback") || t.contains("Exception")
        })
        .cloned()
        .unwrap_or_else(|| stderr_tail.last().cloned().unwrap_or_default());
    let code = code.map(|c| c.to_string()).unwrap_or_else(|| "signal".into());
    if last_error.is_empty() {
        format!("agent exited (code {code})")
    } else {
        format!("agent exited (code {code}): {}", last_error.trim())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct VecSink {
        events: Mutex<Vec<Value>>,
        statuses: Mutex<Vec<SupervisorInfo>>,
    }

    impl Sink for VecSink {
        fn agent_event(&self, e: &Value) {
            self.events.lock().unwrap().push(e.clone());
        }
        fn status(&self, i: &SupervisorInfo) {
            self.statuses.lock().unwrap().push(i.clone());
        }
    }

    #[test]
    fn backoff_grows_and_caps() {
        assert_eq!(backoff(0), Duration::from_secs(1));
        assert_eq!(backoff(3), Duration::from_secs(8));
        assert_eq!(backoff(10), Duration::from_secs(30));
    }

    #[test]
    fn crash_reason_picks_error_line() {
        let tail = vec!["Traceback (most recent call last):".into(), "  File x".into(),
                        "ModuleNotFoundError: No module named 'mss'".into(), "bye".into()];
        assert_eq!(crash_reason(Some(1), &tail), "agent exited (code 1): ModuleNotFoundError: No module named 'mss'");
        assert_eq!(crash_reason(None, &[]), "agent exited (code signal)");
    }

    /// Full round trip against a tiny fake agent written in Python (python3 required).
    #[cfg(unix)]
    #[test]
    fn rpc_events_and_kill_with_fake_agent() {
        let script = r#"
import json, sys
print(json.dumps({"jsonrpc": "2.0", "method": "event", "params": {"type": "ready", "version": 1, "os": "test", "pid": 1}}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req["method"] == "start_task":
        print(json.dumps({"jsonrpc": "2.0", "method": "event", "params": {"type": "state_changed", "state": "running"}}), flush=True)
    print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"echo": req["method"]}}), flush=True)
"#;
        let sink = Arc::new(VecSink::default());
        let s = script.to_string();
        let sup = Supervisor::new(sink.clone(), Arc::new(move || {
            let mut c = Command::new("python3");
            c.args(["-c", &s]);
            c
        }));
        sup.start().unwrap();
        let r = sup.call("ping", json!({}), Duration::from_secs(5)).unwrap();
        assert_eq!(r["echo"], "ping");
        sup.call("start_task", json!({"task": "x"}), Duration::from_secs(5)).unwrap();
        assert!(sup.task_active.load(Ordering::SeqCst));
        assert!(sup.call("not_a_method", json!({}), Duration::from_secs(1)).is_err());
        assert_eq!(sup.info().agent_state, "running");
        let types: Vec<String> = sink.events.lock().unwrap().iter()
            .filter_map(|e| e["type"].as_str().map(String::from)).collect();
        assert_eq!(types, vec!["ready", "state_changed"]);
        sup.kill_switch(false);
        assert_eq!(sup.info().status, Status::Stopped);
        assert!(!sup.task_active.load(Ordering::SeqCst));
        assert!(sup.call("ping", json!({}), Duration::from_secs(1)).is_err());
    }
}
