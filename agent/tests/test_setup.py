"""Hardware detection/recommendation, Ollama setup helpers, setup-wizard RPCs."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from jarvis_agent import ollama_setup
from jarvis_agent.hardware import MODELS, Gpu, Hardware, looks_integrated, parse_nvidia_smi, recommend, vendor_of

from test_server_modules_memory import make_server, messages, rpc, wait_for


# ---- hardware -------------------------------------------------------------- #


def test_parse_nvidia_smi():
    gpus = parse_nvidia_smi("NVIDIA GeForce RTX 3060 Laptop GPU, 6144\nNVIDIA RTX A2000, 4096\nbad line\n")
    assert [(g.name, g.vram_gb, g.vendor) for g in gpus] == [
        ("NVIDIA GeForce RTX 3060 Laptop GPU", 6.0, "nvidia"), ("NVIDIA RTX A2000", 4.0, "nvidia")]


def test_vendor_and_integrated():
    assert vendor_of("AMD Radeon RX 6600") == "amd"
    assert looks_integrated("Intel(R) UHD Graphics 620", 1.0)
    assert not looks_integrated("Intel(R) Arc(TM) A770", 16)
    assert looks_integrated("AMD Radeon(TM) Graphics", 0.5)
    assert not looks_integrated("NVIDIA GeForce RTX 4070", 12)


def hw(ram=16, gpus=(), disk=100.0, os_="windows"):
    return Hardware(os=os_, ram_gb=ram, gpus=list(gpus), disk_free_gb=disk)


@pytest.mark.parametrize("vram,model,ctx", [
    (12, "qwen3-vl:8b", 16384), (8, "qwen3-vl:8b", 8192), (6, "qwen3-vl:4b", 16384),
    (4, "qwen3-vl:4b", 8192), (3, "qwen3-vl:2b", 8192),
])
def test_recommend_gpu_tiers(vram, model, ctx):
    r = recommend(hw(gpus=[Gpu("NVIDIA GeForce RTX", vram, "nvidia")]))
    assert (r.mode, r.model, r.num_ctx) == ("gpu", model, ctx)
    assert r.config_patch()["brain"]["model"] == model
    assert r.download_gb == MODELS[model]["size_gb"]


def test_recommend_cpu_only_and_warnings():
    intel = Gpu("Intel(R) Iris(R) Xe Graphics", 0.1, "intel", True)
    r = recommend(hw(ram=16, gpus=[intel]))
    assert (r.mode, r.model, r.request_timeout_s) == ("cpu", "qwen3-vl:4b", 900.0)
    assert "Intel" in r.summary and any("CPU-only" in w for w in r.warnings)
    r = recommend(hw(ram=8, gpus=[intel]))
    assert r.model == "qwen3-vl:2b"
    r = recommend(hw(ram=4, disk=2))
    assert r.num_ctx == 4096
    assert any("RAM" in w for w in r.warnings) and any("free" in w for w in r.warnings)


def test_recommend_apple_and_amd():
    r = recommend(hw(os_="macos", ram=8, gpus=[Gpu("Apple M2 GPU", 5.3, "apple")]))
    assert r.model == "qwen3-vl:4b" and "unified memory" in r.summary
    r = recommend(hw(gpus=[Gpu("AMD Radeon RX 6700 XT", 12, "amd")]))
    assert r.model == "qwen3-vl:8b" and any("AMD" in w for w in r.warnings)
    d = r.to_dict()
    assert d["config_patch"]["brain"]["provider"] == "ollama" and d["model_label"]


# ---- ollama_setup against a fake Ollama ------------------------------------ #


class FakeOllama(BaseHTTPRequestHandler):
    pulls: list = []

    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/version":
            self._json({"version": "0.13.0"})
        elif self.path == "/api/tags":
            self._json({"models": [{"name": "qwen3-vl:4b"}]})
        else:
            self.send_error(404)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeOllama.pulls.append(req)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        if req["model"] == "nope:1b":
            self.wfile.write(b'{"error":"pull model manifest: file does not exist"}\n')
            return
        for line in [{"status": "pulling manifest"},
                     {"status": "pulling abc", "completed": 50, "total": 100},
                     {"status": "pulling abc", "completed": 100, "total": 100},
                     {"status": "success"}]:
            self.wfile.write((json.dumps(line) + "\n").encode())


@pytest.fixture
def fake_ollama():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_status_running_and_down(fake_ollama):
    s = ollama_setup.status(fake_ollama)
    assert s["running"] and s["installed"] and s["version"] == "0.13.0" and s["models"] == ["qwen3-vl:4b"]
    s = ollama_setup.status("http://127.0.0.1:9")
    assert not s["running"] and s["models"] == []


def test_pull_progress_and_error(fake_ollama):
    seen = []
    r = ollama_setup.pull(fake_ollama, "qwen3-vl:2b", seen.append)
    assert r["ok"] and seen[-1]["status"] == "success"
    assert FakeOllama.pulls[-1] == {"model": "qwen3-vl:2b", "stream": True}
    r = ollama_setup.pull(fake_ollama, "nope:1b", seen.append)
    assert not r["ok"] and "does not exist" in r["message"]
    assert not ollama_setup.pull("http://127.0.0.1:9", "x", seen.append)["ok"]


# ---- server RPCs ----------------------------------------------------------- #


def test_server_system_info_and_pull(fake_ollama, monkeypatch):
    import jarvis_agent.hardware as H

    monkeypatch.setattr(H, "detect", lambda: hw(gpus=[Gpu("NVIDIA GeForce RTX 3060", 6, "nvidia")]))
    s, out = make_server(runner=lambda *a, **k: None)
    s.cfg.brain.ollama_host = fake_ollama
    rpc(s, "system_info", rid=7)
    res = next(m for m in messages(out) if m.get("id") == 7)["result"]
    assert res["recommendation"]["model"] == "qwen3-vl:4b"
    assert res["ollama"]["running"] and "qwen3-vl:8b" in res["models"]

    rpc(s, "pull_model", rid=8, model="qwen3-vl:2b")
    assert wait_for(lambda: any(m.get("params", {}).get("type") == "pull_done" for m in messages(out)))
    evs = [m["params"] for m in messages(out) if m.get("method") == "event"]
    assert any(e["type"] == "pull_progress" for e in evs)
    done = next(e for e in evs if e["type"] == "pull_done")
    assert done["ok"] and done["model"] == "qwen3-vl:2b"

    rpc(s, "pull_model", rid=9, model="bad name")
    assert "error" in next(m for m in messages(out) if m.get("id") == 9)
