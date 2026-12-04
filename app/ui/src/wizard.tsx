import { useEffect, useState } from "react";
import { agent, api, errText, onAgentEvent, type AppInfo, type SupervisorInfo } from "./api";
import { Button, Card, ErrorLine } from "./pages";
import type { SystemInfoResult } from "./protocol";

/** First-run setup: detect the PC, recommend settings, get Ollama + a model ready. */

const STEPS = ["Your PC", "Ollama", "Model", "Done"] as const;

function gb(n: number) {
  return `${n >= 10 ? Math.round(n) : n.toFixed(1)} GB`;
}

function Bar({ done, total }: { done: number; total: number }) {
  const pct = total ? Math.min(100, (done / total) * 100) : 0;
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-zinc-800">
      <div className="h-full bg-sky-500 transition-all" style={{ width: `${pct}%` }} />
    </div>
  );
}

export function SetupWizard({ sup, info, onFinish }: { sup: SupervisorInfo | null; info: AppInfo | null; onFinish: () => void }) {
  const [step, setStep] = useState(0);
  const [sys, setSys] = useState<SystemInfoResult | null>(null);
  const [err, setErr] = useState("");
  const [applied, setApplied] = useState(false);
  const [model, setModel] = useState("");
  const [busy, setBusy] = useState("");
  const [log, setLog] = useState<string[]>([]);
  const [pull, setPull] = useState<{ status: string; completed: number; total: number } | null>(null);
  const running = sup?.status === "running";

  const loadSys = async () => {
    setErr("");
    try {
      const r = await agent("system_info");
      setSys(r);
      setModel((m) => m || r.recommendation.model);
    } catch (e) {
      setErr(errText(e));
    }
  };
  const refreshOllama = async () => {
    try {
      const o = await agent("ollama_status");
      setSys((s) => (s ? { ...s, ollama: o } : s));
    } catch (e) {
      setErr(errText(e));
    }
  };

  useEffect(() => { if (running && !sys) loadSys(); }, [running]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const un = onAgentEvent((e) => {
      if (e.type === "install_log") setLog((l) => [...l.slice(-30), e.message]);
      if (e.type === "install_done") { setBusy(""); setLog((l) => [...l, e.message]); refreshOllama(); }
      if (e.type === "pull_progress") setPull({ status: e.status, completed: e.completed, total: e.total });
      if (e.type === "pull_done") {
        setBusy("");
        setPull(null);
        if (!e.ok) setErr(`Download failed: ${e.message}`);
        refreshOllama();
      }
    });
    return () => { un.then((f) => f()); };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const hw = sys?.hardware;
  const rec = sys?.recommendation;
  const ol = sys?.ollama;
  const installed: string[] = ol?.models ?? [];
  const hasModel = (m: string) => installed.some((x) => x === m || x === `${m}:latest`);

  const apply = async () => {
    if (!rec) return;
    await api.saveConfig(rec.config_patch);
    setApplied(true);
  };
  const chooseModel = async (m: string) => {
    setModel(m);
    await api.saveConfig({ brain: { provider: "ollama", model: m } });
  };
  const finish = async () => {
    await api.saveConfig({ app: { setup_done: true } });
    onFinish();
  };

  return (
    <div className="flex h-screen flex-col">
      <header className="flex items-center gap-3 border-b border-zinc-800 px-6 py-3">
        <span className="text-lg font-semibold tracking-tight">Welcome to Jarvis</span>
        <span className="text-sm text-zinc-500">setup</span>
        <div className="ml-auto flex items-center gap-2 text-sm">
          {STEPS.map((s, i) => (
            <span key={s} className={`rounded-full px-2.5 py-0.5 ${i === step ? "bg-sky-600 text-white" : i < step ? "text-emerald-400" : "text-zinc-500"}`}>
              {i < step ? "✓ " : ""}{s}
            </span>
          ))}
        </div>
      </header>

      <main className="mx-auto w-full max-w-3xl flex-1 space-y-4 overflow-y-auto p-6">
        {!running && (
          <Card title="Preparing the agent">
            <p className="text-sm text-zinc-300">
              {sup?.status === "crashed" ? "The agent stopped; retrying…" : "Starting the Jarvis agent. The first start downloads Python and its packages, which can take a few minutes."}
            </p>
            {sup?.reason && <p className="mt-2 truncate font-mono text-xs text-zinc-500" title={sup.reason}>{sup.reason}</p>}
          </Card>
        )}
        <ErrorLine err={err} />

        {running && step === 0 && (
          <Card title="Your PC" right={<Button kind="ghost" onClick={loadSys}>Re-scan</Button>}>
            {!sys && !err && <p className="text-sm text-zinc-500">Detecting hardware…</p>}
            {hw && rec && (
              <div className="space-y-4">
                <dl className="grid grid-cols-[140px_1fr] gap-1.5 text-sm">
                  <dt className="text-zinc-500">System</dt><dd>{hw.os_version || hw.os} ({hw.arch})</dd>
                  <dt className="text-zinc-500">Processor</dt><dd>{hw.cpu || "unknown"}{hw.cpu_cores ? ` · ${hw.cpu_cores} cores` : ""}</dd>
                  <dt className="text-zinc-500">Memory</dt><dd>{hw.ram_gb ? gb(hw.ram_gb) : "unknown"} RAM</dd>
                  <dt className="text-zinc-500">Graphics</dt>
                  <dd>{(hw.gpus ?? []).length === 0 ? "none found" : (hw.gpus as any[]).map((g) => (
                    <div key={g.name}>{g.name}{g.vram_gb ? ` · ${gb(g.vram_gb)}` : ""}{g.integrated ? " (integrated)" : ""}</div>
                  ))}</dd>
                  <dt className="text-zinc-500">Free disk</dt><dd>{hw.disk_free_gb ? gb(hw.disk_free_gb) : "unknown"}</dd>
                </dl>
                <div className="rounded-lg border border-sky-900 bg-sky-950/40 p-3 text-sm">
                  <p className="font-medium text-sky-300">Recommended for this PC</p>
                  <p className="mt-1 text-zinc-300">{rec.summary}</p>
                  <ul className="mt-2 space-y-0.5 text-zinc-300">
                    <li>Model: <b>{rec.model_label}</b> <span className="text-zinc-500">({rec.model}, {rec.download_gb} GB download)</span></li>
                    <li>Runs on: <b>{rec.mode === "gpu" ? "GPU" : "CPU"}</b> · {rec.expected_speed}</li>
                    <li>Context window {rec.num_ctx} · screenshots {rec.screenshot_max_side}px · timeout {rec.request_timeout_s}s</li>
                  </ul>
                  {(rec.warnings ?? []).map((w: string) => <p key={w} className="mt-1 text-amber-400">⚠ {w}</p>)}
                </div>
                <div className="flex gap-2">
                  <Button kind="primary" onClick={async () => { await apply(); setStep(1); }}>Apply recommended settings</Button>
                  <Button kind="ghost" onClick={() => setStep(1)}>Skip, keep my settings</Button>
                </div>
              </div>
            )}
          </Card>
        )}

        {running && step === 1 && (
          <Card title="Ollama" right={<Button kind="ghost" onClick={refreshOllama}>Re-check</Button>}>
            <p className="mb-3 text-sm text-zinc-400">Jarvis runs its AI model on this PC with Ollama, so screenshots never leave your computer.</p>
            {ol && (
              <p className="text-sm">
                {ol.running ? <span className="text-emerald-400">✓ Ollama {ol.version} is running</span>
                  : ol.installed ? <span className="text-amber-400">Ollama is installed but not running</span>
                  : <span className="text-red-400">Ollama is not installed</span>}
              </p>
            )}
            <div className="mt-3 flex gap-2">
              {ol && !ol.installed && (
                <Button kind="primary" disabled={!!busy} onClick={async () => { setBusy("install"); setLog([]); await agent("ollama_install").catch((e) => { setErr(errText(e)); setBusy(""); }); }}>
                  {busy === "install" ? "Installing…" : info?.os === "windows" ? "Install Ollama" : "Download Ollama"}
                </Button>
              )}
              {ol && ol.installed && !ol.running && (
                <Button kind="primary" disabled={!!busy} onClick={async () => {
                  setBusy("start");
                  const r = await agent("ollama_start").catch((e) => ({ ok: false, message: errText(e) }));
                  setBusy("");
                  if (!r.ok) setErr(r.message);
                  refreshOllama();
                }}>{busy === "start" ? "Starting…" : "Start Ollama"}</Button>
              )}
              <Button disabled={!ol?.running} onClick={() => setStep(2)}>Next</Button>
              <Button kind="ghost" onClick={() => setStep(0)}>Back</Button>
            </div>
            {log.length > 0 && <pre className="mt-3 max-h-40 overflow-y-auto rounded bg-zinc-950 p-2 text-xs text-zinc-400">{log.join("\n")}</pre>}
          </Card>
        )}

        {running && step === 2 && rec && (
          <Card title="Model">
            <p className="mb-3 text-sm text-zinc-400">Pick the vision model Jarvis uses. The recommended one fits this PC; bigger is smarter but slower.</p>
            <div className="space-y-2">
              {Object.entries(sys!.models as Record<string, { size_gb: number; label: string }>).map(([m, meta]) => (
                <label key={m} className={`flex cursor-pointer items-center gap-3 rounded-lg border p-3 text-sm ${model === m ? "border-sky-600 bg-sky-950/30" : "border-zinc-800"}`}>
                  <input type="radio" disabled={!!busy} checked={model === m} onChange={() => chooseModel(m)} />
                  <span className="flex-1">{meta.label} <span className="text-zinc-500">· {m} · {meta.size_gb} GB</span>
                    {m === rec.model && <span className="ml-2 rounded bg-sky-700 px-1.5 text-xs">recommended</span>}</span>
                  {hasModel(m) ? <span className="text-emerald-400">installed</span> : <span className="text-zinc-500">not downloaded</span>}
                </label>
              ))}
              {installed.length > 0 && (
                <p className="text-xs text-zinc-500">Installed in Ollama: {installed.join(", ")}. Any vision model can be chosen later on the Brain page.</p>
              )}
            </div>
            {pull && (
              <div className="mt-3 space-y-1">
                <Bar done={pull.completed} total={pull.total} />
                <p className="text-xs text-zinc-400">{pull.status}{pull.total ? ` · ${gb(pull.completed / 1073741824)} of ${gb(pull.total / 1073741824)}` : ""}</p>
              </div>
            )}
            <div className="mt-3 flex gap-2">
              {!hasModel(model) ? (
                <Button kind="primary" disabled={!!busy || !model} onClick={async () => {
                  setErr(""); setBusy("pull"); setPull({ status: "starting", completed: 0, total: 0 });
                  await chooseModel(model);
                  await agent("pull_model", { model }).catch((e) => { setErr(errText(e)); setBusy(""); setPull(null); });
                }}>{busy === "pull" ? "Downloading…" : `Download ${model}`}</Button>
              ) : (
                <Button kind="primary" onClick={async () => { await chooseModel(model); setStep(3); }}>Use {model}</Button>
              )}
              <Button kind="ghost" onClick={() => setStep(1)}>Back</Button>
            </div>
          </Card>
        )}

        {running && step === 3 && (
          <Card title="All set">
            <div className="space-y-2 text-sm text-zinc-300">
              <p>Jarvis is ready{applied ? " with the recommended settings for this PC" : ""} using <b>{model}</b>.</p>
              {info && (
                <ul className="space-y-1">
                  <li>Open the command bar: <kbd className="rounded bg-zinc-800 px-1.5">{info.hotkeys.command_bar}</kbd></li>
                  <li>Stop everything: <kbd className="rounded bg-zinc-800 px-1.5">{info.hotkeys.kill}</kbd> or <kbd className="rounded bg-zinc-800 px-1.5">Esc</kbd> twice</li>
                  <li>Moving the mouse during a task pauses it.</li>
                </ul>
              )}
              <p className="text-zinc-500">Tip: the Setup page → Checks runs a test call to the model. The first load of a model takes up to a minute.</p>
            </div>
            <div className="mt-4 flex gap-2">
              <Button kind="primary" onClick={finish}>Open Jarvis</Button>
              <Button kind="ghost" onClick={() => setStep(2)}>Back</Button>
            </div>
          </Card>
        )}
      </main>
      <footer className="border-t border-zinc-800 px-6 py-2 text-xs text-zinc-500">
        Jarvis {info?.version ?? ""} · Developed by {info?.developer || "Momen Shili"}
        <button className="float-right hover:text-zinc-300" onClick={finish}>Skip setup</button>
      </footer>
    </div>
  );
}
