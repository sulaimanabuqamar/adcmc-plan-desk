"""One model interface. Every model call in the system goes through `ModelClient.complete`,
so any model — hosted or a local open-weight one — is added by configuration only.

Providers:
  anthropic       Claude models via the Anthropic Messages API
  gemini          Google Gemini via the Generative Language API
  openai_compat   any OpenAI-compatible chat endpoint: Ollama, LM Studio, vLLM, llama.cpp
                  server (local, offline), or hosted ones such as Groq / OpenRouter
  replay          cache only — never touches the network (exact re-runs, offline demo)
  scripted        canned answers for the automated tests

Every call is made at temperature 0 and cached on disk, keyed by a hash of the full
request, so a re-run reproduces the scorecard exactly and costs nothing.
Only standard-library networking is used (no SDK dependencies).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


class ModelError(RuntimeError):
    pass


class CacheMiss(ModelError):
    pass


@dataclass
class ModelSpec:
    name: str                 # judge name used in reports, e.g. "claude"
    provider: str             # anthropic | gemini | openai_compat | replay | scripted
    model: str                # provider model id
    family: str               # model family label (matched against plan.drafted_by_model)
    local: bool = False
    api_key_env: str | None = None
    base_url: str | None = None
    max_tokens: int = 4096
    granularity: str = "domain"   # "domain" (one call per rubric domain) or "plan" (one call per plan)
    min_interval_s: float = 0.0   # rate limiting between calls (free tiers)
    role: str = "panel"           # "panel" (always judges) or "reserve" (joins only when needed)
    timeout_s: float = 180.0
    extra: dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "ModelSpec":
        known = {f for f in ModelSpec.__dataclass_fields__}
        return ModelSpec(**{k: v for k, v in d.items() if k in known},
                         extra={k: v for k, v in d.items() if k not in known})

    def public(self) -> dict[str, Any]:
        return {"model": self.model, "family": self.family, "local": self.local}


def _http_json(url: str, payload: dict, headers: dict[str, str], timeout: float) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:800]
        raise ModelError(f"HTTP {e.code} from {url.split('?')[0]}: {body}") from e
    except urllib.error.URLError as e:
        raise ModelError(f"cannot reach {url.split('?')[0]}: {e.reason}") from e


class ModelClient:
    """Base client. Subclasses implement `_call`. Caching and retries live here."""

    def __init__(self, spec: ModelSpec, cache_dir: str | Path | None = None, offline: bool = False):
        self.spec = spec
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.offline = offline
        self._last = 0.0
        import threading
        self._lock = threading.Lock()
        self.stats = {"calls": 0, "cache_hits": 0, "errors": 0}

    # ---- cache ---------------------------------------------------------------
    def request_key(self, system: str, user: str) -> str:
        # The provider is deliberately not part of the key: a replay (cache-only) client for
        # the same model id reproduces the original run exactly.
        blob = json.dumps({"model": self.spec.model, "system": system, "user": user, "temperature": 0,
                           "max_tokens": self.spec.max_tokens}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def _cache_path(self, key: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / self.spec.model.replace("/", "_").replace(":", "_") / key[:2] / f"{key}.json"

    def complete(self, system: str, user: str) -> tuple[str, dict[str, Any]]:
        """Return (text, meta). meta carries the cache key and whether it was a cache hit."""
        key = self.request_key(system, user)
        path = self._cache_path(key)
        if path and path.exists():
            rec = json.loads(path.read_text(encoding="utf-8"))
            self.stats["cache_hits"] += 1
            return rec["response"], {"cache_key": key, "cached": True, "model": self.spec.model, "created_at": rec.get("created_at")}
        if self.offline:
            raise CacheMiss(f"{self.spec.name}: no cached answer for this request (offline/replay mode)")
        if self.spec.min_interval_s > 0:
            with self._lock:  # space out calls for rate-limited free tiers
                wait = self.spec.min_interval_s - (time.time() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.time()
        text = self._with_retries(system, user)
        self.stats["calls"] += 1
        created = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"key": key, "provider": self.spec.provider, "model": self.spec.model,
                                        "family": self.spec.family, "temperature": 0, "system": system, "user": user,
                                        "response": text, "created_at": created},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
        return text, {"cache_key": key, "cached": False, "model": self.spec.model, "created_at": created}

    def _with_retries(self, system: str, user: str, attempts: int = 10) -> str:
        delay = 5.0
        for i in range(attempts):
            try:
                return self._call(system, user)
            except ModelError as e:
                self.stats["errors"] += 1
                msg = str(e)
                if "per day" in msg or "PerDay" in msg:
                    raise  # a daily quota is spent: waiting minutes will not help, fail fast
                retryable = any(t in msg for t in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504", "HTTP 529", "overloaded", "timed out", "cannot reach"))
                if "cannot reach" in msg and ("localhost" in msg or "127.0.0.1" in msg) and i >= 1:
                    retryable = False  # a local server that is not running will not appear by waiting
                if not retryable or i == attempts - 1:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 120)
        raise ModelError("unreachable")

    def _call(self, system: str, user: str) -> str:  # pragma: no cover - abstract
        raise NotImplementedError

    def _key(self) -> str:
        env = self.spec.api_key_env
        val = os.environ.get(env or "", "")
        if env and not val:
            raise ModelError(f"{self.spec.name}: set the {env} environment variable (see README)")
        return val


class AnthropicClient(ModelClient):
    def _call(self, system: str, user: str) -> str:
        url = (self.spec.base_url or "https://api.anthropic.com") + "/v1/messages"
        payload = {"model": self.spec.model, "max_tokens": self.spec.max_tokens,
                   "system": system, "messages": [{"role": "user", "content": user}]}
        if not self.spec.extra.get("omit_temperature"):
            payload["temperature"] = 0
        out = _http_json(url, payload, {"x-api-key": self._key(), "anthropic-version": "2023-06-01"}, self.spec.timeout_s)
        parts = [b.get("text", "") for b in out.get("content", []) if b.get("type") == "text"]
        if not parts:
            raise ModelError(f"{self.spec.name}: empty response: {str(out)[:300]}")
        return "".join(parts)


class GeminiClient(ModelClient):
    def _call(self, system: str, user: str) -> str:
        base = self.spec.base_url or "https://generativelanguage.googleapis.com/v1beta"
        url = f"{base}/models/{self.spec.model}:generateContent"
        payload = {"systemInstruction": {"parts": [{"text": system}]},
                   "contents": [{"role": "user", "parts": [{"text": user}]}],
                   "generationConfig": {"temperature": 0, "maxOutputTokens": self.spec.max_tokens,
                                        "responseMimeType": "application/json"}}
        tc = self.spec.extra.get("thinking_budget")
        if tc is not None:
            payload["generationConfig"]["thinkingConfig"] = {"thinkingBudget": int(tc)}
        out = _http_json(url, payload, {"x-goog-api-key": self._key()}, self.spec.timeout_s)
        try:
            parts = out["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        except (KeyError, IndexError) as e:
            raise ModelError(f"{self.spec.name}: unexpected response: {str(out)[:300]}") from e


class OpenAICompatClient(ModelClient):
    def _call(self, system: str, user: str) -> str:
        base = (self.spec.base_url or "http://localhost:11434/v1").rstrip("/")
        headers = {}
        if self.spec.api_key_env:
            headers["authorization"] = f"Bearer {self._key()}"
        payload = {"model": self.spec.model, "temperature": 0, "max_tokens": self.spec.max_tokens,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self.spec.extra.get("json_mode", True):
            payload["response_format"] = {"type": "json_object"}
        if "seed" in self.spec.extra:
            payload["seed"] = self.spec.extra["seed"]
        out = _http_json(base + "/chat/completions", payload, headers, self.spec.timeout_s)
        try:
            return out["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as e:
            raise ModelError(f"{self.spec.name}: unexpected response: {str(out)[:300]}") from e


class ScriptedClient(ModelClient):
    """Test double: `responder(system, user) -> text`. Still goes through the cache."""

    def __init__(self, spec: ModelSpec, responder: Callable[[str, str], str], cache_dir=None):
        super().__init__(spec, cache_dir)
        self.responder = responder

    def _call(self, system: str, user: str) -> str:
        return self.responder(system, user)


def make_client(spec: ModelSpec, cache_dir: str | Path | None, offline: bool = False) -> ModelClient:
    p = spec.provider
    if p == "anthropic":
        return AnthropicClient(spec, cache_dir, offline)
    if p == "gemini":
        return GeminiClient(spec, cache_dir, offline)
    if p in ("openai_compat", "ollama", "openai"):
        return OpenAICompatClient(spec, cache_dir, offline)
    if p == "replay":
        return ModelClient(spec, cache_dir, offline=True)
    raise ModelError(f"unknown provider {p!r}")
