"""Model access: one interface, an offline stand-in, and a local endpoint stub.

Nothing here reads a credential from disk or the environment on its own. The
local gateway refuses to start without an explicit configuration file passed by
the caller, because "it found a key lying around" is how a project starts
spending someone's money without being asked.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

from .core import ProviderUnavailable, canon, sha256_text


@dataclass
class ModelResult:
    text: str
    provider: str
    model: str
    tokens_in: int | None
    tokens_out: int | None
    cost_units: int


class Gateway:
    name = "abstract"

    def complete(self, prompt: str, *, max_tokens: int = 512) -> ModelResult:
        raise NotImplementedError


class OfflineGateway(Gateway):
    """A labelled stand-in. It answers from templates and never pretends to be a
    language model; the UI says so on every turn."""
    name = "offline"

    def complete(self, prompt: str, *, max_tokens: int = 512) -> ModelResult:
        text = ("[离线替身] 这不是语言模型的回答。"
                f"收到 {len(prompt)} 字符的请求；真实自然语言理解尚未接通。")
        return ModelResult(text=text, provider="offline", model="template-v0",
                           tokens_in=None, tokens_out=None, cost_units=0)


class LocalGateway(Gateway):
    """Talks to a local OpenAI-compatible endpoint when explicitly configured.

    Deliberately does not import a key from the environment: a missing config is
    a hard failure with an instruction, not a silent search.
    """
    name = "local"

    def __init__(self, config_path: str | None = None):
        if not config_path or not os.path.exists(config_path):
            raise ProviderUnavailable(
                "local model not configured",
                detail={"expected": "a JSON file with {base_url, model, api_key_env} "
                                    "passed explicitly as --model-config"})
        cfg = json.load(open(config_path, encoding="utf-8"))
        for k in ("base_url", "model", "api_key_env"):
            if k not in cfg:
                raise ProviderUnavailable(f"model config missing {k}")
        self.base_url = cfg["base_url"]
        self.model = cfg["model"]
        self.key_env = cfg["api_key_env"]
        if not os.environ.get(self.key_env):
            raise ProviderUnavailable(
                f"environment variable {self.key_env} is not set",
                detail={"note": "the key is read at call time, never stored"})

    def complete(self, prompt: str, *, max_tokens: int = 512) -> ModelResult:
        import urllib.request
        body = json.dumps({"model": self.model, "max_tokens": max_tokens,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request(
            self.base_url.rstrip("/") + "/chat/completions", body,
            {"Content-Type": "application/json",
             "Authorization": f"Bearer {os.environ[self.key_env]}"})
        with urllib.request.urlopen(req, timeout=30) as resp:      # noqa: S310
            data = json.loads(resp.read())
        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        return ModelResult(text=text, provider="local", model=self.model,
                           tokens_in=usage.get("prompt_tokens"),
                           tokens_out=usage.get("completion_tokens"), cost_units=0)


def trajectory_record(situation: str, state_summary: dict, action: str,
                      outcome: str, affect: dict | None = None) -> dict:
    """The schema a future training run would consume.

    It carries the situation, a coarse state summary and the action/outcome --
    not the private text, not the raw event log. Export is opt-in per instance.
    """
    return {"schema": "karen.trajectory.v1",
            "situation": situation[:400],
            "state": {k: state_summary[k] for k in
                      ("state_version", "interest_count", "affect_valence") if k in state_summary},
            "action": action,
            "outcome": outcome[:400],
            "affect": {k: affect[k] for k in
                       ("valence", "arousal", "control", "uncertainty", "relation")}
            if affect else None,
            "hash": sha256_text(canon([situation[:400], action, outcome[:400]]))}


def export_trajectories(store, path: str, *, consent: bool) -> dict:
    """Refuses without explicit consent. Private items are never included."""
    if not consent:
        return {"exported": 0, "reason": "consent flag not set"}
    rows = []
    for r in store.conn.execute(
            "SELECT * FROM events WHERE kind='observation' AND producer='world'"
            " ORDER BY id LIMIT 5000"):
        p = json.loads(r["payload"])
        rows.append({"schema": "karen.trajectory.v1", "event": r["id"],
                     "action": f"{p.get('object')}.{p.get('action')}",
                     "outcome": (p.get("text") or "")[:400]})
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"exported": len(rows), "path": path,
            "note": "只含世界动作的简短结果，不含私人空间内容与原始事件"}
