import { useEffect, useRef, useState } from "react";
import { agent, api, errText, inTauri, onEvent, type AppInfo } from "./api";
import { ApprovalBar, BrainPage, Button, HistoryPage, LivePage, MemoryPage, ModulesPage, SafetyPage, SetupPage } from "./pages";
import { useAgent } from "./useAgent";
import { SetupWizard } from "./wizard";

const PAGES = [
  ["live", "Live"], ["history", "Timeline"], ["modules", "Modules"], ["safety", "Safety"],
  ["brain", "Brain"], ["memory", "Memory"], ["setup", "Setup"],
] as const;
type Page = (typeof PAGES)[number][0];

const STATE_COLOR: Record<string, string> = {
  idle: "bg-emerald-500", running: "bg-sky-500 animate-pulse", paused: "bg-amber-500",
  waiting_approval: "bg-amber-500 animate-pulse", stopping: "bg-red-500", offline: "bg-zinc-600",
};

function Dashboard() {
  const [v, dispatch] = useAgent();
  const [page, setPage] = useState<Page>("live");
  const [info, setInfo] = useState<AppInfo | null>(null);
  const [wizard, setWizard] = useState(false);
  useEffect(() => {
    if (!inTauri) return;
    api.appInfo().then(setInfo).catch(() => {});
    api.configFile().then((c) => setWizard(!c?.app?.setup_done)).catch(() => {});
  }, []);
  const active = !["idle", "offline"].includes(v.state);

  if (wizard) return <SetupWizard sup={v.sup} info={info} onFinish={() => setWizard(false)} />;

  return (
    <div className="flex h-screen flex-col">
      <header className="flex items-center gap-3 border-b border-zinc-800 px-5 py-2.5">
        <span className="text-lg font-semibold tracking-tight">Jarvis</span>
        <span className={`h-2.5 w-2.5 rounded-full ${STATE_COLOR[v.state] ?? "bg-zinc-500"}`} />
        <span className="text-sm text-zinc-400">{v.state.replace("_", " ")}{v.step ? ` · step ${v.step}` : ""}</span>
        {v.recording && <span className="rounded bg-red-600/80 px-2 py-0.5 text-xs">● listening</span>}
        {v.sup?.status === "crashed" && (
          <span className="truncate text-sm text-red-400" title={v.sup.reason}>Agent crashed: {v.sup.reason} (restarting…)</span>
        )}
        <div className="ml-auto flex gap-2">
          {v.state === "paused"
            ? <Button onClick={() => agent("resume")}>Resume</Button>
            : <Button disabled={!active} onClick={() => agent("pause")}>Pause</Button>}
          <Button kind="danger" onClick={() => api.killSwitch()} title={info ? `${info.hotkeys.kill} or Esc twice` : ""}>STOP</Button>
        </div>
      </header>
      <ApprovalBar v={v} />
      {v.notices.length > 0 && (
        <div className="space-y-1 border-b border-zinc-800 bg-zinc-900 px-5 py-2">
          {v.notices.map((n) => (
            <div key={n.id} className="flex justify-between text-sm text-zinc-300">
              <span>{n.text}</span>
              <button className="text-zinc-500 hover:text-zinc-300" onClick={() => dispatch({ t: "dismiss", id: n.id })}>×</button>
            </div>
          ))}
        </div>
      )}
      <div className="flex min-h-0 flex-1">
        <nav className="w-44 shrink-0 space-y-0.5 border-r border-zinc-800 p-3">
          {PAGES.map(([id, label]) => (
            <button key={id} onClick={() => setPage(id)}
              className={`block w-full rounded-lg px-3 py-1.5 text-left text-sm ${page === id ? "bg-zinc-800 text-white" : "text-zinc-400 hover:bg-zinc-900"}`}>
              {label}{id === "live" && v.approvals.length > 0 && <span className="ml-2 rounded bg-amber-600 px-1.5 text-xs">{v.approvals.length}</span>}
            </button>
          ))}
          <div className="pt-4">
            <Button kind="ghost" onClick={() => api.restartAgent()}>Restart agent</Button>
          </div>
          <p className="px-3 pt-6 text-[11px] leading-tight text-zinc-600">Jarvis {info?.version}<br />by {info?.developer || "Momen Shili"}</p>
        </nav>
        <main className="min-w-0 flex-1 overflow-y-auto p-5">
          {!inTauri && <p className="mb-4 text-amber-400">Open this UI through the Jarvis app (npm run tauri dev).</p>}
          {v.sup && v.sup.status !== "running" && (page !== "live" || v.sup.status === "starting") && (
            <p className="mb-4 truncate text-sm text-amber-400" title={v.sup.reason}>The agent is {v.sup.status}. {v.sup.reason}</p>
          )}
          {page === "live" && <LivePage v={v} />}
          {page === "history" && <HistoryPage />}
          {page === "modules" && <ModulesPage />}
          {page === "safety" && <SafetyPage />}
          {page === "brain" && <BrainPage />}
          {page === "memory" && <MemoryPage />}
          {page === "setup" && <SetupPage info={info} onWizard={() => setWizard(true)} />}
        </main>
      </div>
    </div>
  );
}

/** Small always-on-top window opened with the command-bar hotkey. */
function CommandBar() {
  const [task, setTask] = useState("");
  const [err, setErr] = useState("");
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    ref.current?.focus();
    const un = onEvent("commandbar-open", () => { setErr(""); setTimeout(() => ref.current?.focus(), 30); });
    return () => { un.then((f) => f()); };
  }, []);
  const run = async () => {
    try {
      await agent("start_task", { task });
      setTask("");
      await api.hideCommandBar();
      await api.showMain();
    } catch (e) {
      setErr(errText(e));
    }
  };
  return (
    <div className="flex h-screen flex-col justify-center bg-zinc-900 px-4">
      <input ref={ref} value={task} onChange={(e) => setTask(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" && task.trim()) run(); if (e.key === "Escape") api.hideCommandBar(); }}
        placeholder="Ask Jarvis to do something…  (Enter to run, Esc to close)"
        className="w-full bg-transparent text-xl outline-none placeholder:text-zinc-500" />
      {err && <p className="truncate text-xs text-red-400" title={err}>{err}</p>}
    </div>
  );
}

export default function App() {
  return window.location.hash === "#commandbar" ? <CommandBar /> : <Dashboard />;
}
