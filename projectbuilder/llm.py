"""Which LLM runs the agents: provider, pinned models, clients and cost.

Provider: PB_PROVIDER (openai|claude) if set, else OpenAI when OPENAI_API_KEY is present, else Claude when
ANTHROPIC_API_KEY is present, else OpenAI. Models are pinned here (Viraj's choice, 2026-12-08): step agents
on GPT-6.2 Sol, the fix agent (script edits) on GPT-6.2 Astra. Keys are only read from the environment by the
SDKs; nothing here stores or prints them.
"""

from __future__ import annotations

import os
from typing import Mapping

PROVIDERS = ("openai", "claude")
ROLES = ("step", "fix")

OPENAI_STEP_MODEL = "gpt-6.2-sol"
OPENAI_FIX_MODEL = "gpt-6.2-astra"
CLAUDE_MODEL = "claude-opus-5-5"

# USD per million tokens: (fresh input, cached input, output). Check https://openai.com/api/pricing and
# https://www.anthropic.com/pricing before trusting a bill; these are estimates for the usage log (cache writes
# are counted at the fresh input price; Claude bills them 25% higher). Claude Opus 5.5 from Anthropic's model
# table, 2026-11-03.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.0, 0.20, 20.0),
    "gpt-6.2-astra": (8.0, 0.40, 40.0),
    "gpt-6.2-sol": (2.0, 0.20, 10.0),
}


KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "PB_PROVIDER")


def saved_user_variable(name: str) -> str | None:
    """A Windows user environment variable as saved (HKCU\\Environment), or None. A terminal opened from an app
    that was already running when the key was saved does not have it in its environment."""
    try:
        import winreg
    except ImportError:          # not Windows
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            value, _ = winreg.QueryValueEx(k, name)
    except OSError:
        return None
    return value if isinstance(value, str) else None


def load_saved_keys(env: dict | None = None, read=saved_user_variable) -> list[str]:
    """Fill in API keys (and PB_PROVIDER) missing from this process's environment from the saved Windows user
    variables. Values stay in this process; returns the names it filled, never the values."""
    env = os.environ if env is None else env
    filled = []
    for name in KEY_NAMES:
        if not env.get(name):
            value = (read(name) or "").strip()
            if value:
                env[name] = value
                filled.append(name)
    return filled


def provider(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    chosen = (env.get("PB_PROVIDER") or "").strip().lower()
    if chosen:
        if chosen not in PROVIDERS:
            raise ValueError(f"PB_PROVIDER={chosen!r}: use one of {', '.join(PROVIDERS)}")
        return chosen
    if env.get("OPENAI_API_KEY"):
        return "openai"
    if env.get("ANTHROPIC_API_KEY"):
        return "claude"
    return "openai"


def model_for(role: str, provider_: str) -> str:
    if role not in ROLES:
        raise ValueError(f"role {role!r}: use one of {', '.join(ROLES)}")
    if provider_ == "claude":
        return CLAUDE_MODEL
    return OPENAI_STEP_MODEL if role == "step" else OPENAI_FIX_MODEL


def client_for(provider_: str):
    if provider_ == "openai":
        import openai
        return openai.OpenAI()
    import anthropic
    return anthropic.Anthropic()


def cost_usd(model: str, usage: Mapping[str, float]) -> float | None:
    p = PRICES.get(model)
    if p is None:
        return None
    fresh = usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
    return (fresh * p[0] + usage.get("cache_read_input_tokens", 0) * p[1] + usage.get("output_tokens", 0) * p[2]) / 1e6
