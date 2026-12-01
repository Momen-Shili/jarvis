import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";

type AppInfo = { version: string; support_dir: string; log_dir: string };

const SECTIONS = ["Live view", "Timeline", "Approvals", "Modules", "Safety", "Logs & cost", "Setup"];

export default function App() {
  const [info, setInfo] = useState<AppInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    invoke<AppInfo>("app_info").then(setInfo).catch((e) => setError(String(e)));
  }, []);

  return (
    <div className="flex h-screen">
      <aside className="w-52 shrink-0 border-r border-zinc-800 bg-zinc-900/60 p-4">
        <div className="mb-6 flex items-center gap-2">
          <span className="h-2.5 w-2.5 rounded-full bg-zinc-500" title="agent: not connected" />
          <span className="text-lg font-semibold tracking-tight">Jarvis</span>
        </div>
        <nav className="space-y-1 text-sm">
          {SECTIONS.map((s, i) => (
            <div
              key={s}
              className={`rounded-md px-3 py-1.5 ${i === 0 ? "bg-zinc-800 text-white" : "text-zinc-500"}`}
            >
              {s}
            </div>
          ))}
        </nav>
      </aside>

      <main className="flex-1 overflow-auto p-8">
        <h1 className="text-2xl font-semibold">Control center</h1>
        <p className="mt-1 text-sm text-zinc-400">
          Milestone 1 shell. The agent supervisor, kill switch and live view arrive in milestones 5–6.
        </p>

        <div className="mt-8 grid max-w-2xl grid-cols-[9rem_1fr] gap-y-2 rounded-lg border border-zinc-800 bg-zinc-900 p-5 font-mono text-sm">
          {error && <div className="col-span-2 text-red-400">{error}</div>}
          {info && (
            <>
              <span className="text-zinc-500">version</span>
              <span>{info.version}</span>
              <span className="text-zinc-500">support dir</span>
              <span className="break-all">{info.support_dir}</span>
              <span className="text-zinc-500">logs</span>
              <span className="break-all">{info.log_dir}</span>
            </>
          )}
          {!info && !error && <span className="col-span-2 text-zinc-500">loading…</span>}
        </div>
      </main>
    </div>
  );
}
