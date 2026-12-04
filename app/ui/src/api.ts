import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import type { AgentEvent, MethodName, Methods } from "./protocol";

export const inTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

export interface SupervisorInfo {
  status: "starting" | "running" | "crashed" | "stopped";
  pid: number | null;
  restarts: number;
  reason: string;
  agent_state: string;
  command: string;
}

export interface AppInfo {
  version: string;
  developer: string;
  bundled: boolean;
  os: "macos" | "windows" | "other";
  support_dir: string;
  log_dir: string;
  config_path: string;
  agent_dir: string;
  hotkeys: { command_bar: string; push_to_talk: string; kill: string; kill_double_esc: boolean };
  esc_watcher: boolean;
}

/** Typed JSON-RPC call to the agent through the Rust supervisor. */
export function agent<M extends MethodName>(method: M, params?: Methods[M][0]): Promise<Methods[M][1]> {
  return invoke("agent_call", { method, params: params ?? {} });
}

export const api = {
  appInfo: () => invoke<AppInfo>("app_info"),
  status: () => invoke<SupervisorInfo>("supervisor_status"),
  restartAgent: () => invoke<void>("restart_agent"),
  killSwitch: () => invoke<void>("kill_switch"),
  configFile: () => invoke<Record<string, any>>("get_config_file"),
  saveConfig: (patch: Record<string, any>) => invoke<Record<string, any>>("save_config", { patch }),
  setSecret: (name: string, value: string) => invoke<void>("set_secret", { name, value }),
  hasSecret: (name: string) => invoke<boolean>("has_secret", { name }),
  getAutostart: () => invoke<boolean>("get_autostart"),
  setAutostart: (enabled: boolean) => invoke<void>("set_autostart", { enabled }),
  openLogs: () => invoke<void>("open_logs"),
  showMain: () => invoke<void>("show_main"),
  hideCommandBar: () => invoke<void>("hide_command_bar"),
};

export function onAgentEvent(cb: (e: AgentEvent) => void): Promise<UnlistenFn> {
  return listen<AgentEvent>("agent-event", (e) => cb(e.payload));
}

export function onStatus(cb: (s: SupervisorInfo) => void): Promise<UnlistenFn> {
  return listen<SupervisorInfo>("supervisor-status", (e) => cb(e.payload));
}

export function onEvent<T>(name: string, cb: (payload: T) => void): Promise<UnlistenFn> {
  return listen<T>(name, (e) => cb(e.payload));
}

export function errText(e: unknown): string {
  return typeof e === "string" ? e : e instanceof Error ? e.message : JSON.stringify(e);
}
