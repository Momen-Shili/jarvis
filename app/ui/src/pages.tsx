import { useEffect, useState, type ReactNode } from "react";
import { agent, api, errText, type AppInfo } from "./api";
import type { AgentView } from "./useAgent";

// ---------------------------------------------------------------------------
// small UI kit
// ---------------------------------------------------------------------------

export function Card({ title, children, right }: { title?: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
      {(title || right) && (
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-semibold tracking-wide text-zinc-300 uppercase">{title}</h2>
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

export function Button({ children, onClick, kind = "default", disabled, title }: {
  children: ReactNode; onClick?: () => void; kind?: "default" | "primary" | "danger" | "ghost"; disabled?: boolean; title?: string;
}) {
  const styles = {
    default: "bg-zinc-800 hover:bg-zinc-700 text-zinc-100",
    primary: "bg-sky-600 hover:bg-sky-500 text-white",
    danger: "bg-red-600 hover:bg-red-500 text-white",
    ghost: "hover:bg-zinc-800 text-zinc-300",
  }[kind];
  return (
    <button title={title} disabled={disabled} onClick={onClick}
      className={`rounded-lg px-3 py-1.5 text-sm font-medium transition disabled:opacity-40 ${styles}`}>
      {children}
    </button>
  );
}

export function Toggle({ on, onChange, disabled }: { on: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <button disabled={disabled} onClick={() => onChange(!on)} role="switch" aria-checked={on}
      className={`relative h-6 w-11 shrink-0 rounded-full transition disabled:opacity-40 ${on ? "bg-sky-600" : "bg-zinc-700"}`}>
      <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white transition ${on ? "left-5.5" : "left-0.5"}`} />
    </button>
  );
}

const input = "w-full rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-sm outline-none focus:border-sky-600";

function Field({ label, help, children }: { label: string; help?: string; children: ReactNode }) {
  return (
    <label className="block space-y-1">
      <span className="text-sm text-zinc-300">{label}</span>
      {children}
      {help && <span className="block text-xs text-zinc-500">{help}</span>}
    </label>
  );
}

export function useAsync<T>(fn: () => Promise<T>, deps: unknown[] = []): [T | null, string, () => void] {
  const [data, setData] = useState<T | null>(null);
  const [err, setErr] = useState("");
  const [n, setN] = useState(0);
  useEffect(() => {
    let live = true;
    fn().then((d) => live && (setData(d), setErr(""))).catch((e) => live && setErr(errText(e)));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, n]);
  return [data, err, () => setN((x) => x + 1)];
}

export function ErrorLine({ err }: { err: string }) {
  return err ? <p className="text-sm whitespace-pre-wrap text-red-400">{err}</p> : null;
}

// ---------------------------------------------------------------------------
// Live view
// ---------------------------------------------------------------------------

const KIND_STYLE: Record<string, string> = {
  thought: "text-zinc-300 italic", action: "text-sky-300", result: "text-zinc-400", blocked: "text-red-400",
  approval: "text-amber-300", override: "text-amber-300", done: "text-emerald-300 font-medium", notice: "text-zinc-400",
};

export function LivePage({ v }: { v: AgentView }) {
  const [task, setTask] = useState("");
  const [err, setErr] = useState("");
  const busy = v.state !== "idle";
  const start = async () => {
    setErr("");
    try {
      await agent("start_task", { task });
      setTask("");
    } catch (e) {
      setErr(errText(e));
    }
  };
  return (
    <div className="grid h-full grid-cols-[1fr_380px] gap-4">
      <div className="flex min-h-0 flex-col gap-4">
        <Card>
          <div className="flex gap-2">
            <input className={input} placeholder="What should Jarvis do? e.g. open Notepad and write a shopping list"
              value={task} onChange={(e) => setTask(e.target.value)} disabled={busy}
              onKeyDown={(e) => e.key === "Enter" && task.trim() && !busy && start()} />
            <Button kind="primary" onClick={start} disabled={busy || !task.trim()}>Run</Button>
          </div>
          <ErrorLine err={err} />
          {v.task && <p className="mt-2 text-sm text-zinc-400">Task: <span className="text-zinc-200">{v.task}</span></p>}
        </Card>
        <Card title="Screen" right={<span className="text-xs text-zinc-500">
          {v.screenshot ? `step ${v.screenshot.step}` : ""}{v.waiting ? ` · thinking ${v.waiting}s` : ""}</span>}>
          {v.screenshot ? (
            <img alt="what Jarvis sees" className="w-full rounded-lg border border-zinc-800"
              src={`data:image/jpeg;base64,${v.screenshot.image}`} />
          ) : (
            <div className="grid h-64 place-items-center text-sm text-zinc-500">The agent's view appears here while a task runs.</div>
          )}
        </Card>
        {v.lastDone && (
          <Card title="Result">
            <p className={v.lastDone.status === "done" ? "text-emerald-300" : "text-amber-300"}>{v.lastDone.status}</p>
            {v.lastDone.text && <p className="mt-1 whitespace-pre-wrap text-zinc-200">{v.lastDone.text}</p>}
          </Card>
        )}
      </div>
      <Card title="Timeline" right={<span className="text-xs text-zinc-500">
        {v.tokens.input + v.tokens.output > 0 ? `${v.tokens.input.toLocaleString()} in · ${v.tokens.output.toLocaleString()} out` : ""}
        {v.tokens.usd ? ` · $${v.tokens.usd.toFixed(4)}` : ""}</span>}>
        <ol className="max-h-[calc(100vh-170px)] space-y-1.5 overflow-y-auto pr-1 text-sm">
          {v.timeline.length === 0 && <li className="text-zinc-500">No steps yet.</li>}
          {v.timeline.map((t) => (
            <li key={t.key} className="flex gap-2">
              <span className="w-6 shrink-0 text-right text-xs text-zinc-600 tabular-nums">{t.step || ""}</span>
              <div className={`${KIND_STYLE[t.kind]} ${t.ok === false ? "!text-red-400" : ""} min-w-0 break-words`}>
                {t.text}
                {t.detail && <div className="text-xs text-zinc-500">{t.detail}</div>}
              </div>
            </li>
          ))}
        </ol>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Approvals
// ---------------------------------------------------------------------------

export function ApprovalBar({ v }: { v: AgentView }) {
  const a = v.approvals[0];
  if (!a) return null;
  const call = a.call as { name?: string; args?: unknown; intent?: string };
  return (
    <div className="border-b border-amber-700/60 bg-amber-950/70 px-5 py-3">
      <div className="flex items-start gap-4">
        <div className="min-w-0 flex-1">
          <p className="font-semibold text-amber-200">Approval needed: {a.reason}</p>
          {call.intent && <p className="text-sm text-amber-100/80">{call.intent}</p>}
          <pre className="mt-1 max-h-32 overflow-auto rounded bg-black/40 p-2 text-xs text-amber-50/90">
            {call.name} {JSON.stringify(call.args, null, 1)}
          </pre>
          <p className="mt-1 text-xs text-amber-200/60">Text the agent read on screen can never authorise anything; only you can.</p>
        </div>
        <div className="flex shrink-0 gap-2">
          <Button kind="danger" onClick={() => agent("deny", { request_id: a.request_id })}>Deny</Button>
          <Button kind="primary" onClick={() => agent("approve", { request_id: a.request_id })}>Approve</Button>
        </div>
      </div>
      {v.approvals.length > 1 && <p className="mt-1 text-xs text-amber-300">+{v.approvals.length - 1} more waiting</p>}
    </div>
  );
}

// ---------------------------------------------------------------------------
// History
// ---------------------------------------------------------------------------

export function HistoryPage() {
  const [data, err, reload] = useAsync(() => agent("get_history", { limit: 100 }));
  const [open, setOpen] = useState<string | null>(null);
  const [events, setEvents] = useState<any[]>([]);
  const show = async (id: string) => {
    setOpen(id);
    try {
      setEvents((await agent("get_task_log", { task_id: id })).events);
    } catch (e) {
      setEvents([{ event: "error", error: errText(e) }]);
    }
  };
  return (
    <div className="space-y-4">
      <Card title="Past tasks" right={<div className="flex gap-2"><Button kind="ghost" onClick={reload}>Refresh</Button>
        <Button kind="ghost" onClick={() => api.openLogs()}>Open log folder</Button></div>}>
        <ErrorLine err={err} />
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-zinc-500"><tr><th className="py-1">When</th><th>Task</th><th>Status</th><th>Steps</th><th>Model</th></tr></thead>
          <tbody>
            {(data?.tasks ?? []).map((t: any) => (
              <tr key={t.id} onClick={() => show(t.id)}
                className={`cursor-pointer border-t border-zinc-800 hover:bg-zinc-800/50 ${open === t.id ? "bg-zinc-800/60" : ""}`}>
                <td className="py-1.5 pr-3 whitespace-nowrap text-zinc-400">{t.started ? new Date(t.started * 1000).toLocaleString() : ""}</td>
                <td className="pr-3">{t.task}</td>
                <td className={`pr-3 ${t.status === "done" ? "text-emerald-400" : "text-amber-400"}`}>{t.status}</td>
                <td className="pr-3 tabular-nums">{t.steps ?? ""}</td>
                <td className="text-zinc-400">{t.model}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {data && data.tasks.length === 0 && <p className="text-sm text-zinc-500">No tasks yet (or memory is off).</p>}
      </Card>
      {open && (
        <Card title="Step log" right={<Button kind="ghost" onClick={() => setOpen(null)}>Close</Button>}>
          <ol className="max-h-[50vh] space-y-1 overflow-auto font-mono text-xs">
            {events.map((e, i) => (
              <li key={i} className="text-zinc-300"><span className="text-sky-400">{e.event}</span>{" "}
                {JSON.stringify({ ...e, event: undefined, ts: undefined, thumbnail: undefined }).slice(0, 400)}</li>
            ))}
          </ol>
        </Card>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Modules (auto-generated from manifest.toml)
// ---------------------------------------------------------------------------

interface ModSetting { key: string; type: string; label: string; help: string; default: any; options: string[]; min: number | null; max: number | null }
interface Mod { id: string; name: string; description: string; version: string; supported: boolean; tools: string[]; settings: ModSetting[] }

function SettingInput({ s, value, onChange }: { s: ModSetting; value: any; onChange: (v: any) => void }) {
  switch (s.type) {
    case "bool":
      return <Toggle on={!!value} onChange={onChange} />;
    case "int":
    case "float":
      return <input type="number" className={input} value={value ?? ""} min={s.min ?? undefined} max={s.max ?? undefined}
        step={s.type === "int" ? 1 : "any"} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))} />;
    case "enum":
      return <select className={input} value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
        {s.options.map((o) => <option key={o} value={o}>{o}</option>)}</select>;
    case "text":
      return <textarea className={`${input} h-24`} value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
    case "list":
      return <input className={input} value={(value ?? []).join(", ")} placeholder="comma separated"
        onChange={(e) => onChange(e.target.value.split(",").map((x) => x.trim()).filter(Boolean))} />;
    default:
      return <input className={input} value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
  }
}

export function ModulesPage() {
  const [data, err, reload] = useAsync(() => agent("get_modules"));
  const [draft, setDraft] = useState<Record<string, Record<string, any>>>({});
  const [msg, setMsg] = useState("");
  const mods = (data?.modules ?? []) as Mod[];
  const enabled = (data?.enabled ?? {}) as Record<string, boolean>;
  const saved = (data?.settings ?? {}) as Record<string, Record<string, any>>;

  const toggle = async (id: string, on: boolean) => {
    await agent("set_module", { id, enabled: on });
    await api.saveConfig({ modules: { [id]: on } });
    reload();
  };
  const save = async (m: Mod) => {
    const settings = draft[m.id] ?? {};
    await agent("set_module", { id: m.id, settings });
    await api.saveConfig({ module_settings: { [m.id]: settings } });
    setDraft((d) => ({ ...d, [m.id]: {} }));
    setMsg(`${m.name} saved`);
    reload();
  };
  return (
    <div className="space-y-4">
      <ErrorLine err={err} />
      {msg && <p className="text-sm text-emerald-400">{msg}</p>}
      {mods.map((m) => {
        const value = (k: string, def: any) => draft[m.id]?.[k] ?? saved[m.id]?.[k] ?? def;
        const dirty = Object.keys(draft[m.id] ?? {}).length > 0;
        return (
          <Card key={m.id} title={m.name} right={<div className="flex items-center gap-3">
            {!m.supported && <span className="text-xs text-zinc-500">not available on this OS</span>}
            <Toggle on={!!enabled[m.id]} disabled={!m.supported} onChange={(on) => toggle(m.id, on)} /></div>}>
            <p className="text-sm text-zinc-400">{m.description}</p>
            {m.tools.length > 0 && <p className="mt-1 text-xs text-zinc-500">Tools: {m.tools.join(", ")}</p>}
            {m.settings.length > 0 && (
              <div className="mt-3 space-y-3">
                {m.settings.map((s) => (
                  <Field key={s.key} label={s.label || s.key} help={s.help}>
                    <SettingInput s={s} value={value(s.key, s.default)}
                      onChange={(v) => setDraft((d) => ({ ...d, [m.id]: { ...(d[m.id] ?? {}), [s.key]: v } }))} />
                  </Field>
                ))}
                <Button kind="primary" disabled={!dirty} onClick={() => save(m)}>Save settings</Button>
              </div>
            )}
          </Card>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Safety
// ---------------------------------------------------------------------------

const CATEGORIES: [string, string][] = [
  ["delete_files", "Deleting files"], ["send_message", "Sending messages / email"], ["purchase", "Purchases & payments"],
  ["personal_data_form", "Forms with personal data"], ["system_settings", "System settings"],
  ["admin", "Administrator rights"], ["install_software", "Installing software"],
];

export function SafetyPage() {
  const [cfg, err, reload] = useAsync(() => agent("get_config"));
  const [msg, setMsg] = useState("");
  const [newApp, setNewApp] = useState("");
  const s = (cfg?.config as any)?.safety;
  if (!s) return <ErrorLine err={err} />;
  const save = async (patch: Record<string, any>) => {
    await api.saveConfig({ safety: patch });
    setMsg("Saved");
    reload();
  };
  return (
    <div className="space-y-4">
      {msg && <p className="text-sm text-emerald-400">{msg}</p>}
      <Card title="Safety level">
        <div className="grid grid-cols-3 gap-3">
          {[["strict", "Ask before every action that changes something."],
            ["normal", "Ask for risky categories and shell commands outside the allowlist."],
            ["autonomous", "Only the always-ask categories and hard blocks stop Jarvis."]].map(([lvl, desc]) => (
            <button key={lvl} onClick={() => save({ level: lvl })}
              className={`rounded-lg border p-3 text-left ${s.level === lvl ? "border-sky-500 bg-sky-950/40" : "border-zinc-700 hover:border-zinc-500"}`}>
              <div className="font-medium capitalize">{lvl}</div>
              <div className="text-xs text-zinc-400">{desc}</div>
            </button>
          ))}
        </div>
        <p className="mt-3 text-xs text-zinc-500">Always blocked at every level: destructive commands (rm -rf on home/root, disk formatting,
          download-and-run), typing card numbers or into password fields, and turning off security protections.</p>
      </Card>
      <Card title="Always ask before">
        <div className="grid grid-cols-2 gap-2">
          {CATEGORIES.map(([id, label]) => {
            const on = s.always_ask.includes(id);
            return (
              <label key={id} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={on} onChange={() =>
                  save({ always_ask: on ? s.always_ask.filter((x: string) => x !== id) : [...s.always_ask, id] })} />
                {label}
              </label>
            );
          })}
        </div>
      </Card>
      <Card title="Per-app rules">
        <label className="mb-3 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={s.block_password_managers}
            onChange={() => save({ block_password_managers: !s.block_password_managers })} />
          Never touch password managers (1Password, Bitwarden, KeePass, …)
        </label>
        <table className="w-full text-sm"><tbody>
          {Object.entries(s.app_rules as Record<string, string>).map(([app, rule]) => (
            <tr key={app} className="border-t border-zinc-800">
              <td className="py-1.5">{app}</td>
              <td><select className={input} value={rule} onChange={(e) => save({ app_rules: { ...s.app_rules, [app]: e.target.value } })}>
                <option value="allow">allow</option><option value="ask">ask</option><option value="block">block</option></select></td>
              <td className="text-right"><Button kind="ghost" onClick={() => {
                const r = { ...s.app_rules }; delete r[app];
                api.saveConfig({ safety: { app_rules: null } }).then(() => save({ app_rules: r }));
              }}>Remove</Button></td>
            </tr>
          ))}
        </tbody></table>
        <div className="mt-2 flex gap-2">
          <input className={input} placeholder="App name, e.g. Outlook or chrome" value={newApp} onChange={(e) => setNewApp(e.target.value)} />
          <Button onClick={() => { if (newApp.trim()) { save({ app_rules: { ...s.app_rules, [newApp.trim()]: "ask" } }); setNewApp(""); } }}>Add (ask)</Button>
        </div>
      </Card>
      <Card title="Shell commands that run without asking">
        <textarea className={`${input} h-24 font-mono`} defaultValue={(s.shell_allowlist ?? []).join("\n")}
          placeholder="Empty = built-in safe list (ls, open, Get-ChildItem, …). One command per line."
          onBlur={(e) => save({ shell_allowlist: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
        <p className="mt-1 text-xs text-zinc-500">Commands that write files, use pipes into other programs, or need admin rights always ask.</p>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Brain (model)
// ---------------------------------------------------------------------------

export function BrainPage() {
  const [cfg, err, reload] = useAsync(() => agent("get_config"));
  const [models, modelsErr, reloadModels] = useAsync(() => agent("list_models"));
  const [check, setCheck] = useState("");
  const [key, setKey] = useState("");
  const [hasKey, setHasKey] = useState(false);
  useEffect(() => { api.hasSecret("gemini_api_key").then(setHasKey).catch(() => {}); }, []);
  const b = (cfg?.config as any)?.brain;
  if (!b) return <ErrorLine err={err} />;
  const save = async (patch: Record<string, any>) => { await api.saveConfig({ brain: patch }); reload(); };
  return (
    <div className="space-y-4">
      <Card title="Model">
        <div className="grid grid-cols-2 gap-4">
          <Field label="Provider">
            <select className={input} value={b.provider} onChange={(e) => save({ provider: e.target.value }).then(reloadModels)}>
              <option value="ollama">Ollama (local, private)</option><option value="gemini">Gemini Computer Use (cloud)</option>
            </select>
          </Field>
          <Field label="Model" help={b.provider === "ollama" ? "Vision models installed in Ollama. Install more with `ollama pull <name>`; compare them with `uv run jarvis-bench`." : ""}>
            <div className="flex gap-2">
              <input className={input} list="models" value={b.model} onChange={(e) => save({ model: e.target.value })} />
              <datalist id="models">{(models?.models ?? []).map((m) => <option key={m} value={m} />)}</datalist>
            </div>
          </Field>
        </div>
        <ErrorLine err={modelsErr} />
        <div className="mt-3 flex items-center gap-3">
          <Button onClick={async () => { setCheck("Checking… (the first load of a model can take a minute)");
            const r = await agent("check_brain").catch((e) => ({ ok: false, message: errText(e) }));
            setCheck(`${r.ok ? "✓" : "✗"} ${r.message}`); }}>Test model</Button>
          <span className="text-sm text-zinc-300">{check}</span>
        </div>
      </Card>
      {b.provider === "ollama" ? (
        <Card title="Ollama">
          <div className="grid grid-cols-2 gap-4">
            <Field label="Server"><input className={input} defaultValue={b.ollama_host} onBlur={(e) => save({ ollama_host: e.target.value })} /></Field>
            <Field label="Context window (num_ctx)" help="16384 fits a screenshot + element list + a few steps. Lower it on small GPUs.">
              <input type="number" className={input} defaultValue={b.num_ctx} onBlur={(e) => save({ num_ctx: Number(e.target.value) })} /></Field>
            <Field label="Coordinates" help="auto: Qwen2.5-VL uses pixels, others a 0-1000 grid.">
              <select className={input} value={b.coordinate_mode} onChange={(e) => save({ coordinate_mode: e.target.value })}>
                <option value="auto">auto</option><option value="grid">0-1000 grid</option><option value="pixels">pixels</option></select></Field>
            <Field label="Keep model loaded for"><input className={input} defaultValue={b.keep_alive} onBlur={(e) => save({ keep_alive: e.target.value })} /></Field>
          </div>
        </Card>
      ) : (
        <Card title="Gemini API key">
          <p className="mb-2 text-sm text-zinc-400">Stored in the {navigator.userAgent.includes("Windows") ? "Windows Credential Manager" : "macOS Keychain"}, never in config.toml.
            {hasKey ? " A key is saved." : " No key saved."}</p>
          <div className="flex gap-2">
            <input type="password" className={input} placeholder="Paste a new key" value={key} onChange={(e) => setKey(e.target.value)} />
            <Button kind="primary" disabled={!key} onClick={async () => { await api.setSecret("gemini_api_key", key); setKey(""); setHasKey(true); }}>Save</Button>
            {hasKey && <Button kind="ghost" onClick={async () => { await api.setSecret("gemini_api_key", ""); setHasKey(false); }}>Remove</Button>}
          </div>
        </Card>
      )}
      <Card title="Limits">
        <div className="grid grid-cols-3 gap-4">
          <Field label="Max steps per task"><input type="number" className={input} defaultValue={b.max_steps} onBlur={(e) => save({ max_steps: Number(e.target.value) })} /></Field>
          <Field label="Screenshot size (long side)"><input type="number" className={input} defaultValue={b.screenshot_max_side} onBlur={(e) => save({ screenshot_max_side: Number(e.target.value) })} /></Field>
          <Field label="Request timeout (s)"><input type="number" className={input} defaultValue={b.request_timeout_s} onBlur={(e) => save({ request_timeout_s: Number(e.target.value) })} /></Field>
        </div>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Memory
// ---------------------------------------------------------------------------

export function MemoryPage() {
  const [data, err, reload] = useAsync(() => agent("memory_notes"));
  const [text, setText] = useState("");
  return (
    <div className="space-y-4">
      <Card title="Add a note">
        <div className="flex gap-2">
          <input className={input} placeholder="e.g. My work browser is Edge; save documents to Documents\Work"
            value={text} onChange={(e) => setText(e.target.value)} />
          <Button kind="primary" disabled={!text.trim()} onClick={async () => { await agent("memory_add", { text }); setText(""); reload(); }}>Remember</Button>
        </div>
        <p className="mt-1 text-xs text-zinc-500">Relevant notes are added to new tasks. Stored only on this computer.</p>
      </Card>
      <Card title="Notes">
        <ErrorLine err={err} />
        <ul className="space-y-1 text-sm">
          {(data?.notes ?? []).map((n: any) => (
            <li key={n.id} className="flex items-start justify-between gap-3 border-t border-zinc-800 py-1.5">
              <span>{n.text} <span className="text-xs text-zinc-500">({n.source})</span></span>
              <Button kind="ghost" onClick={async () => { await agent("memory_delete", { id: n.id }); reload(); }}>Forget</Button>
            </li>
          ))}
        </ul>
        {data && data.notes.length === 0 && <p className="text-sm text-zinc-500">Nothing remembered yet.</p>}
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Setup / permissions
// ---------------------------------------------------------------------------

export function SetupPage({ info, onWizard }: { info: AppInfo | null; onWizard?: () => void }) {
  const [data, err, reload] = useAsync(() => agent("check_setup"));
  const [auto, setAuto] = useState<boolean | null>(null);
  useEffect(() => { api.getAutostart().then(setAuto).catch(() => setAuto(null)); }, []);
  return (
    <div className="space-y-4">
      <Card title="Checks" right={<div className="flex gap-1">{onWizard && <Button kind="ghost" onClick={onWizard}>Setup wizard</Button>}<Button kind="ghost" onClick={reload}>Re-check</Button></div>}>
        {!data && !err && <p className="text-sm text-zinc-500">Checking… (includes a test call to the model)</p>}
        <ErrorLine err={err} />
        <ul className="space-y-2">
          {(data?.checks ?? []).map((c: any) => (
            <li key={c.name} className="text-sm">
              <span className={c.ok ? "text-emerald-400" : "text-red-400"}>{c.ok ? "✓" : "✗"}</span>{" "}
              <span className="font-medium">{c.name}</span> <span className="text-zinc-400">{c.detail}</span>
              {!c.ok && c.fix && <pre className="mt-1 rounded bg-zinc-950 p-2 text-xs whitespace-pre-wrap text-zinc-300">{c.fix}</pre>}
            </li>
          ))}
        </ul>
      </Card>
      <Card title="Hotkeys">
        {info && (
          <ul className="space-y-1 text-sm">
            <li>Command bar: <kbd className="rounded bg-zinc-800 px-1.5">{info.hotkeys.command_bar}</kbd></li>
            <li>Push to talk (hold): <kbd className="rounded bg-zinc-800 px-1.5">{info.hotkeys.push_to_talk}</kbd> (Voice module)</li>
            <li>Kill switch: <kbd className="rounded bg-zinc-800 px-1.5">{info.hotkeys.kill}</kbd> or press <kbd className="rounded bg-zinc-800 px-1.5">Esc</kbd> twice during a task
              {!info.esc_watcher && <span className="text-amber-400"> — Esc-twice is unavailable: {info.os === "macos"
                ? "give Jarvis Accessibility + Input Monitoring in System Settings → Privacy & Security, then restart it."
                : "the keyboard hook could not be installed."}</span>}</li>
            <li>Moving the mouse during a task pauses it (Human override module).</li>
          </ul>
        )}
        <p className="mt-2 text-xs text-zinc-500">Change hotkeys in config.toml under [hotkeys] (command_bar, push_to_talk, kill) and restart Jarvis.</p>
      </Card>
      <Card title="Start at login">
        <div className="flex items-center gap-3"><Toggle on={!!auto} disabled={auto === null}
          onChange={async (v) => { await api.setAutostart(v); setAuto(v); }} /><span className="text-sm text-zinc-300">Start Jarvis in the tray when I log in</span></div>
      </Card>
      {info && (
        <Card title="Paths">
          <dl className="grid grid-cols-[160px_1fr] gap-1 text-sm">
            <dt className="text-zinc-500">Config</dt><dd className="font-mono text-xs">{info.config_path}</dd>
            <dt className="text-zinc-500">Logs</dt><dd className="font-mono text-xs">{info.log_dir}</dd>
            <dt className="text-zinc-500">Agent</dt><dd className="font-mono text-xs">{info.agent_dir}</dd>
            <dt className="text-zinc-500">Version</dt><dd className="text-xs">{info.version} ({info.os}{info.bundled ? ", installed" : ", development"})</dd>
          </dl>
        </Card>
      )}
      <Card title="About">
        <p className="text-sm text-zinc-300">Jarvis — a personal AI agent that uses your computer like a human.</p>
        <p className="mt-1 text-sm text-zinc-400">Developed by <span className="text-zinc-200">{info?.developer || "Momen Shili"}</span> · © 2026</p>
      </Card>
    </div>
  );
}
