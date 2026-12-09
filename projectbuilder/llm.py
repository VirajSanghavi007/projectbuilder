"""Which LLM runs the agents: provider, pinned models, clients and cost.

Provider: PB_PROVIDER (openai|claude|gemini) if set, else OpenAI when OPENAI_API_KEY is present, else Claude when
ANTHROPIC_API_KEY is present, else Gemini when GEMINI_API_KEY is present, else OpenAI. Default models (Viraj's
choice, 2026-12-08/09): OpenAI steps on GPT-6.2 Sol and fixes on GPT-6.2 Astra; Anthropic on Claude Opus 5.5;
Gemini steps on Gemini 4 Neon and fixes on Gemini 4 Carbon (Google's strongest). The reviewer may pick any other
model per project (MODELS lists the offered ones; any well-formed id is accepted). Keys are only read from the
environment by the SDKs; nothing here stores or prints them.
"""

from __future__ import annotations

import os
import re
from typing import Mapping

PROVIDERS = ("openai", "claude", "gemini")
ROLES = ("step", "fix")

OPENAI_STEP_MODEL = "gpt-6.2-sol"
OPENAI_FIX_MODEL = "gpt-6.2-astra"
CLAUDE_MODEL = "claude-opus-5-5"
GEMINI_STEP_MODEL = "gemini-4-neon"
GEMINI_FIX_MODEL = "gemini-4-carbon"

DEFAULTS = {"openai": {"step": OPENAI_STEP_MODEL, "fix": OPENAI_FIX_MODEL},
            "claude": {"step": CLAUDE_MODEL, "fix": CLAUDE_MODEL},
            "gemini": {"step": GEMINI_STEP_MODEL, "fix": GEMINI_FIX_MODEL}}
# What the page offers per provider, defaults first (Gemini ids checked against its live model list, 2026-12-09).
MODELS = {"openai": [OPENAI_STEP_MODEL, OPENAI_FIX_MODEL],
          "claude": [CLAUDE_MODEL, "claude-fable-5-2", "claude-sonnet-5-5", "claude-haiku-5-5"],
          "gemini": [GEMINI_STEP_MODEL, GEMINI_FIX_MODEL, "gemini-4-hydrogen", "gemini-4-argon", "gemini-3.8-flash",
                     "gemini-3.5-flash-lite"]}
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")

# USD per million tokens: (fresh input, cached input, output). Check https://openai.com/api/pricing and
# https://www.anthropic.com/pricing before trusting a bill; these are estimates for the usage log (cache writes
# are counted at the fresh input price; Claude bills them 25% higher). Claude Opus 5.5 from Anthropic's model
# table, 2026-11-03.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.0, 0.20, 20.0),
    "gpt-6.2-astra": (8.0, 0.40, 40.0),
    "gpt-6.2-sol": (2.0, 0.20, 10.0),
}


KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "PB_PROVIDER")
KEY_FOR = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}
LABELS = {"openai": "OpenAI", "claude": "Anthropic", "gemini": "Gemini"}


def has_key(provider_: str, env: Mapping[str, str] | None = None) -> bool:
    """True when the provider's API key is in the environment (the value is never read out)."""
    env = os.environ if env is None else env
    return bool((env.get(KEY_FOR[provider_]) or "").strip())


def choices(env: Mapping[str, str] | None = None) -> list[dict]:
    """What the page's model picker offers: each provider, its default step and fix models, the models it may
    pick from and whether its key is set."""
    return [{"provider": p, "label": LABELS[p], "model": model_for("step", p), "defaults": dict(DEFAULTS[p]),
             "models": list(MODELS[p]), "available": has_key(p, env)} for p in PROVIDERS]


def settings(provider_: str, step: str | None = None, fix: str | None = None) -> dict:
    """A checked {provider, step, fix}: a blank model means the provider's default. Raises ValueError."""
    if provider_ not in PROVIDERS:
        raise ValueError(f"provider {provider_!r}: use one of {', '.join(PROVIDERS)}")
    out = {"provider": provider_}
    for role, m in (("step", step), ("fix", fix)):
        m = (m or "").strip() or DEFAULTS[provider_][role]
        if not MODEL_RE.match(m):
            raise ValueError(f"model {m!r} is not a model id")
        out[role] = m
    return out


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
    if env.get("GEMINI_API_KEY"):
        return "gemini"
    return "openai"


def model_for(role: str, provider_: str) -> str:
    if role not in ROLES:
        raise ValueError(f"role {role!r}: use one of {', '.join(ROLES)}")
    return DEFAULTS.get(provider_, DEFAULTS["openai"])[role]


def client_for(provider_: str):
    if provider_ == "openai":
        import openai
        return openai.OpenAI()
    if provider_ == "gemini":
        from google import genai
        return genai.Client(api_key=os.environ.get("GEMINI_API_KEY") or None)
    import anthropic
    return anthropic.Anthropic()


def cost_usd(model: str, usage: Mapping[str, float]) -> float | None:
    p = PRICES.get(model)
    if p is None:
        return None
    fresh = usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
    return (fresh * p[0] + usage.get("cache_read_input_tokens", 0) * p[1] + usage.get("output_tokens", 0) * p[2]) / 1e6
