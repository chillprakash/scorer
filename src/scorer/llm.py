"""One client for every OpenAI-compatible endpoint: DeepInfra and the local
model. Every call returns tokens, latency and cost, so traces and evals can
add them up. Prices come from DeepInfra's own price list (cached daily),
never typed in by hand.

Models are named `provider/model`, e.g. `deepinfra/deepseek-ai/DeepSeek-V4.1-Flash`
or `local/inkling-2-mini`.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

CACHE = Path(__file__).resolve().parents[2] / "data" / "cache"
USD_INR = float(os.environ.get("SCORER_USD_INR", "84.0"))

PROVIDERS = {
    "deepinfra": {"url": "https://api.deepinfra.com/v1/openai", "key_env": "DEEPINFRA_API_KEY"},
    "local": {"url": os.environ.get("SCORER_LOCAL_URL", "http://127.0.0.1:9128/v1"), "key_env": None},
    "splash": {"url": os.environ.get("SCORER_SPLASH_URL", "http://127.0.0.1:9140/v1"), "key_env": None},  # Splash on this Mac
}


def _deepinfra_key() -> str:
    k = os.environ.get("DEEPINFRA_API_KEY")
    if k:
        return k
    auth = Path.home() / ".pi" / "agent" / "auth.json"  # the key Pi already uses on this machine
    if auth.exists():
        return json.loads(auth.read_text())["deepinfra"]["key"]
    raise RuntimeError("Set DEEPINFRA_API_KEY")


def prices() -> dict[str, tuple[float, float]]:
    """USD per million input and output tokens, by DeepInfra model name."""
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "deepinfra-prices.json"
    if not f.exists() or time.time() - f.stat().st_mtime > 86400:
        r = httpx.get("https://api.deepinfra.com/models/list", headers={"Authorization": f"Bearer {_deepinfra_key()}"}, timeout=60)
        r.raise_for_status()
        table = {}
        for m in r.json():
            p = m.get("pricing") or {}
            if p.get("type") == "tokens":
                table[m["model_name"]] = (p["cents_per_input_token"] * 1e4, p["cents_per_output_token"] * 1e4)
            elif p.get("type") == "input_tokens":
                table[m["model_name"]] = (p["cents_per_input_token"] * 1e4, 0.0)
        f.write_text(json.dumps(table, indent=0))
    return {k: tuple(v) for k, v in json.loads(f.read_text()).items()}


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    ms: int = 0
    usd: float = 0.0
    calls: int = 0
    list_usd: float = 0.0   # API list price of a subscription call (claude/ models); not charged

    def add(self, o: "Usage") -> None:
        for k in ("input_tokens", "output_tokens", "cached_tokens", "ms", "usd", "calls", "list_usd"):
            setattr(self, k, getattr(self, k) + getattr(o, k))

    @property
    def inr(self) -> float:
        return self.usd * USD_INR


@dataclass
class Reply:
    content: str
    tool_calls: list[dict]
    usage: Usage
    raw: dict = field(repr=False, default_factory=dict)


class LLM:
    def __init__(self, model: str, temperature: float = 0.0, timeout: float = 120.0):
        provider, name = model.split("/", 1)
        self.model, self.provider, self.name = model, provider, name
        cfg = PROVIDERS[provider]
        key = _deepinfra_key() if provider == "deepinfra" else None
        self.http = httpx.Client(base_url=cfg["url"], timeout=timeout,
                                 headers={"Authorization": f"Bearer {key}"} if key else {})
        self.temperature = temperature
        self.price = prices().get(name, (0.0, 0.0)) if provider == "deepinfra" else (0.0, 0.0)

    def chat(self, messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 1500,
             tool_choice: str | dict = "auto") -> Reply:
        body = {"model": self.name, "messages": messages, "temperature": self.temperature, "max_tokens": max_tokens}
        if "qwen" in self.name.lower():
            # Qwen thinks before answering by default; in a tool loop that spends the token budget on hidden text.
            body["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice
        t0 = time.monotonic()
        for attempt in range(4):
            try:
                r = self.http.post("/chat/completions", json=body)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(f"{r.status_code}", request=r.request, response=r)
                r.raise_for_status()
                break
            except (httpx.HTTPStatusError, httpx.TransportError):
                if attempt == 3:
                    raise
                time.sleep(1.5 * 2 ** attempt)
        d = r.json()
        msg = d["choices"][0]["message"]
        u = d.get("usage") or {}
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        usage = Usage(u.get("prompt_tokens", 0), u.get("completion_tokens", 0), cached,
                      int((time.monotonic() - t0) * 1000), calls=1)
        usage.usd = (usage.input_tokens * self.price[0] + usage.output_tokens * self.price[1]) / 1e6
        return Reply(msg.get("content") or "", msg.get("tool_calls") or [], usage, d)
