"""`jarvis-bench`: compare the vision models installed in Ollama on Jarvis-style steps.

    uv run jarvis-bench                 # every installed vision model, 6 trials each
    uv run jarvis-bench qwen3-vl:4b gemma3:4b --trials 10

Each trial draws a synthetic app window with labelled buttons and asks the model
to click one of them, twice: once WITH the numbered element list (how Jarvis
normally works) and once WITHOUT it (pure visual grounding, the fallback).
Reports JSON validity, accuracy and latency. It only uses models you already
installed; it never downloads anything.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
from dataclasses import dataclass, field

from PIL import Image, ImageDraw, ImageFont

from .accessibility import AppTree, UIElement
from .config import load_config
from .geometry import Display, Frame, Rect
from .llm.ollama import OllamaError, OllamaProvider
from .observation import format_elements
from .prompts import build_json_prompt

W, H = 1280, 800
LABELS = ["Save", "Cancel", "Open", "Delete", "Settings", "Help", "Search", "Print", "Share",
          "Export", "Import", "Refresh", "Back", "Next", "Undo", "Redo", "Copy", "Paste"]


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def make_scene(rng: random.Random, n_buttons: int = 8) -> tuple[Image.Image, AppTree, dict[str, UIElement]]:
    img = Image.new("RGB", (W, H), (236, 239, 244))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 36], fill=(52, 58, 70))
    d.text((14, 9), "Document Editor", fill=(240, 240, 240), font=_font(18))
    d.rectangle([40, 120, W - 40, H - 60], fill=(255, 255, 255), outline=(200, 205, 215))
    labels = rng.sample(LABELS, n_buttons)
    placed: list[Rect] = []
    elements: dict[str, UIElement] = {}
    font = _font(20)
    for i, lab in enumerate(labels):
        for _ in range(200):
            bw, bh = 110 + rng.randint(0, 40), 40
            x, y = rng.randint(60, W - 60 - bw), rng.randint(140, H - 80 - bh)
            r = Rect(x, y, bw, bh)
            if all(r.intersection(Rect(p.x - 12, p.y - 12, p.w + 24, p.h + 24)) is None for p in placed):
                break
        placed.append(r)
        d.rounded_rectangle([r.x, r.y, r.x2, r.y2], radius=8, fill=(58, 120, 220))
        tw = d.textlength(lab, font=font)
        d.text((r.x + (r.w - tw) / 2, r.y + 9), lab, fill="white", font=font)
        elements[lab] = UIElement(id=10 + i * 3, role="AXButton", title=lab, frame=r, depth=1, enabled=True)
    win = UIElement(id=1, role="AXWindow", title="Document Editor", frame=Rect(0, 0, W, H),
                    children=list(elements.values()))
    return img, AppTree("Document Editor", "bench", 0, [win]), elements


@dataclass
class Score:
    trials: int = 0
    valid: int = 0
    correct: int = 0
    latencies: list[float] = field(default_factory=list)

    def row(self) -> str:
        lat = f"{statistics.median(self.latencies):5.1f}s" if self.latencies else "   - "
        return f"{self.correct}/{self.trials} correct, {self.valid}/{self.trials} valid JSON, median {lat}"


def judge(turn, target: UIElement, coord_mode: str) -> tuple[bool, bool]:
    """(valid, correct)"""
    if turn.blocked_reason or not turn.calls:
        return (not turn.blocked_reason, False)
    c = turn.calls[0]
    if c.name == "click_element":
        return True, int(c.args.get("element_id", -1)) == target.id
    if c.name in ("click", "double_click"):
        x, y = float(c.args["x"]) * W / 1000, float(c.args["y"]) * H / 1000
        f = target.frame
        assert f is not None
        return True, f.x - 4 <= x <= f.x2 + 4 and f.y - 4 <= y <= f.y2 + 4
    return True, False


def bench_model(model: str, trials: int, seed: int, host: str, num_ctx: int, log=print) -> dict[str, Score]:
    p = OllamaProvider(model=model, host=host, num_ctx=num_ctx, max_repairs=1, timeout_s=600)
    p.check()
    display = Display(0, 0, Rect(0, 0, W, H), W, H, True, "benchmark screen")
    frame = Frame(Rect(0, 0, W, H), W, H)
    scores = {"with_elements": Score(), "vision_only": Score()}
    rng = random.Random(seed)
    for t in range(trials):
        img, tree, els = make_scene(rng)
        target = rng.choice(list(els.values()))
        task = f'Click the "{target.title}" button.'
        for mode, sc in scores.items():
            obs = format_elements(tree, frame, p.coord_mode) if mode == "with_elements" else \
                "UI elements: (not available - use the screenshot)"
            prompt = build_json_prompt(display, [display], coord_mode=p.coord_mode, image_size=(W, H))
            t0 = time.time()
            try:
                turn = p.start(task, img, system_prompt=prompt, functions=[], observation=obs)
            except (OllamaError, TimeoutError) as e:
                log(f"  {mode}: error {e}")
                sc.trials += 1
                continue
            dt = time.time() - t0
            valid, ok = judge(turn, target, p.coord_mode)
            sc.trials += 1
            sc.valid += valid
            sc.correct += ok
            if t > 0 or trials == 1:  # first call includes model load time
                sc.latencies.append(dt)
            log(f"  trial {t + 1} {mode:13s} {'✓' if ok else '✗'} {dt:5.1f}s  "
                f"{(turn.calls[0].name + ' ' + str(turn.calls[0].args)) if turn.calls else turn.blocked_reason or turn.text}"[:140])
    return scores


def vision_models(p: OllamaProvider) -> list[str]:
    out = []
    for name in p.installed_models():
        try:
            caps = p._transport("POST", "/api/show", {"model": name}, 30).get("capabilities") or []
        except OllamaError:
            continue
        if "vision" in caps:
            out.append(name)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jarvis-bench", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("models", nargs="*", help="model names (default: every installed vision model)")
    ap.add_argument("--trials", type=int, default=6)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--config")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    probe = OllamaProvider(host=cfg.brain.ollama_host)
    try:
        models = a.models or vision_models(probe)
    except OllamaError as e:
        print(e, file=sys.stderr)
        return 2
    if not models:
        print("No vision models installed in Ollama. Install one on this machine, e.g.:\n"
              "  ollama pull qwen3-vl:4b", file=sys.stderr)
        return 2
    results = {}
    for m in models:
        print(f"\n== {m} ==", flush=True)
        try:
            results[m] = bench_model(m, a.trials, a.seed, cfg.brain.ollama_host, cfg.brain.num_ctx)
        except OllamaError as e:
            print(f"  skipped: {e}")
    print("\nSummary")
    for m, sc in results.items():
        print(f"  {m:28s} with elements: {sc['with_elements'].row()}")
        print(f"  {'':28s} vision only  : {sc['vision_only'].row()}")
    if results:
        best = max(results, key=lambda m: (results[m]["with_elements"].correct, results[m]["vision_only"].correct,
                                           -statistics.median(results[m]["with_elements"].latencies or [999])))
        print(f"\nBest here: {best}. Set it with brain.model = \"{best}\" in config.toml "
              f"(or the Brain page in the control center).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
