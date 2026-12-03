import { useEffect, useReducer } from "react";
import { api, inTauri, onAgentEvent, onEvent, onStatus, type SupervisorInfo } from "./api";
import type { AgentEvent, ApprovalRequestEvent } from "./protocol";

export interface TimelineItem {
  key: string;
  step: number;
  kind: "thought" | "action" | "result" | "blocked" | "notice" | "done" | "override" | "approval";
  text: string;
  detail?: string;
  ok?: boolean;
  time: number;
}

export interface AgentView {
  sup: SupervisorInfo | null;
  state: string;
  taskId: string | null;
  task: string | null;
  step: number;
  waiting: number; // seconds the model has been thinking
  screenshot: { image: string; width: number; height: number; step: number } | null;
  timeline: TimelineItem[];
  approvals: ApprovalRequestEvent[];
  tokens: { input: number; output: number; usd: number };
  notices: { id: number; text: string }[];
  lastDone: { status: string; text: string; logDir: string } | null;
  recording: boolean;
}

const initial: AgentView = {
  sup: null, state: "offline", taskId: null, task: null, step: 0, waiting: 0, screenshot: null,
  timeline: [], approvals: [], tokens: { input: 0, output: 0, usd: 0 }, notices: [], lastDone: null,
  recording: false,
};

type Action =
  | { t: "event"; e: AgentEvent }
  | { t: "status"; s: SupervisorInfo }
  | { t: "recording"; on: boolean }
  | { t: "dismiss"; id: number }
  | { t: "kill" };

let seq = 0;
const item = (step: number, kind: TimelineItem["kind"], text: string, extra: Partial<TimelineItem> = {}): TimelineItem =>
  ({ key: `${Date.now()}-${seq++}`, step, kind, text, time: Date.now(), ...extra });

function short(v: unknown, n = 140): string {
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

function reduce(v: AgentView, a: Action): AgentView {
  if (a.t === "status") return { ...v, sup: a.s, state: a.s.status === "running" ? a.s.agent_state : "offline" };
  if (a.t === "recording") return { ...v, recording: a.on };
  if (a.t === "dismiss") return { ...v, notices: v.notices.filter((n) => n.id !== a.id) };
  if (a.t === "kill")
    return { ...v, approvals: [], notices: [...v.notices, { id: seq++, text: "Kill switch: agent stopped, keys released." }] };
  const e = a.e;
  switch (e.type) {
    case "state_changed": {
      const fresh = e.state === "running" && e.task_id && e.task_id !== v.taskId;
      return {
        ...v, state: e.state, taskId: e.task_id ?? (e.state === "idle" ? null : v.taskId), task: e.task ?? v.task,
        ...(fresh ? { timeline: [], tokens: { input: 0, output: 0, usd: 0 }, screenshot: null, step: 0, lastDone: null } : {}),
        waiting: e.state === "running" ? v.waiting : 0,
      };
    }
    case "observe":
      return { ...v, screenshot: { image: e.image, width: e.width, height: e.height, step: e.step } };
    case "waiting":
      return { ...v, waiting: e.elapsed };
    case "step": {
      const add: TimelineItem[] = [];
      if (e.thought) add.push(item(e.step, "thought", e.thought));
      return { ...v, step: e.step, waiting: 0, timeline: [...v.timeline, ...add] };
    }
    case "action":
      return { ...v, timeline: [...v.timeline, item(e.step, "action", `${e.name} ${short(e.args, 100)}`, { detail: e.intent })] };
    case "action_result":
      return {
        ...v,
        timeline: [...v.timeline, item(e.step, "result", e.error ? e.error : short(e.output ?? "ok"), { ok: !e.error })],
      };
    case "blocked":
      return { ...v, timeline: [...v.timeline, item(v.step, "blocked", e.reason, { detail: short(e.call) })] };
    case "approval_request":
      return {
        ...v, approvals: [...v.approvals.filter((x) => x.request_id !== e.request_id), e],
        timeline: [...v.timeline, item(v.step, "approval", `Asked you: ${e.reason}`)],
      };
    case "approval_resolved":
      return {
        ...v, approvals: v.approvals.filter((x) => x.request_id !== e.request_id),
        timeline: [...v.timeline, item(v.step, "approval", e.approved ? "You approved" : "You declined", { ok: e.approved })],
      };
    case "cost_update":
      return { ...v, tokens: { input: e.input_tokens, output: e.output_tokens, usd: e.usd } };
    case "human_override":
      return { ...v, timeline: [...v.timeline, item(v.step, "override", "You moved the mouse — task paused.")] };
    case "notice":
      return { ...v, notices: [...v.notices.slice(-4), { id: seq++, text: e.message }] };
    case "error":
      return { ...v, notices: [...v.notices.slice(-4), { id: seq++, text: `Error: ${e.message}` }] };
    case "task_done":
      return {
        ...v, approvals: [], waiting: 0,
        lastDone: { status: e.status, text: e.final_text, logDir: e.log_dir },
        timeline: [...v.timeline, item(e.steps, "done", `${e.status}${e.final_text ? ": " + e.final_text : ""}`, { ok: e.status === "done" })],
      };
    case "voice_transcript":
      return e.text ? { ...v, notices: [...v.notices.slice(-4), { id: seq++, text: `Heard: “${e.text}”` }] } : v;
    default:
      return v;
  }
}

export function useAgent(): [AgentView, (a: Action) => void] {
  const [view, dispatch] = useReducer(reduce, initial);
  useEffect(() => {
    if (!inTauri) return;
    const subs = [
      onAgentEvent((e) => dispatch({ t: "event", e })),
      onStatus((s) => dispatch({ t: "status", s })),
      onEvent<boolean>("voice-recording", (on) => dispatch({ t: "recording", on })),
      onEvent<null>("kill-switch", () => dispatch({ t: "kill" })),
    ];
    api.status().then((s) => dispatch({ t: "status", s })).catch(() => {});
    return () => {
      subs.forEach((p) => p.then((un) => un()));
    };
  }, []);
  return [view, dispatch];
}
