# news_fetcher/llm_client.py
#
# Thin dispatch layer so the rest of the pipeline doesn't care whether the
# backend is a home Ollama box, Gemini, Anthropic, or any OpenAI-compatible
# endpoint (Groq, OpenRouter, and through OpenRouter's base URL anything else
# speaking that API). Selected independently for text generation and embeddings via
# LLM_PROVIDER / EMBEDDING_PROVIDER so either can be flipped back to "ollama"
# with no code changes once Ollama is reachable again.
#
# Chat and embedding providers are selected separately -- see get_embedding().

import math
import os
import re
import time
import logging
import requests
from news_fetcher import saved_settings

logger = logging.getLogger(__name__)

LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "ollama").strip().lower()
# Optional separate provider for the fast tier, so the ~1,140 mechanical calls
# in a run can go somewhere different from the ~65 summary/deep-report calls --
# e.g. a local Ollama box for classification with a cloud model for summaries.
# Blank means "same as LLM_PROVIDER", exactly the convention OLLAMA_FAST_MODEL
# and friends already use, so an install that only ever set LLM_PROVIDER keeps
# sending everything to one backend.
LLM_FAST_PROVIDER = os.environ.get("LLM_FAST_PROVIDER", "").strip().lower() or LLM_PROVIDER
EMBEDDING_SEND_DIMENSIONS = os.environ.get("EMBEDDING_SEND_DIMENSIONS", "true").strip().lower() not in (
    "0", "false", "no", "off",
)
EMBEDDING_PROVIDER = os.environ.get("EMBEDDING_PROVIDER", "ollama").strip().lower()

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "")
# Optional second Ollama host used when OLLAMA_HOST is unreachable -- e.g. an
# always-on CPU box that covers for a Wake-on-LAN GPU box while it sleeps or
# wakes. Leave blank to keep the original single-host behavior unchanged.
OLLAMA_FALLBACK_HOST = os.environ.get("OLLAMA_FALLBACK_HOST", "")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "")
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "nomic-embed-text")

# Optional smaller/faster model for the pipeline's high-volume mechanical calls
# (story-grouping confirmation, topic classification, headline generation,
# outlet bias) -- see generate_text()'s `tier` argument. A full pipeline run
# makes ~1,100 of those against ~65 summary/deep-report calls, so this is where
# nearly all the wall-clock goes. Leave blank to use OLLAMA_MODEL for
# everything, which is exactly the old single-model behavior.
OLLAMA_FAST_MODEL = os.environ.get("OLLAMA_FAST_MODEL", "") or OLLAMA_MODEL


def _parse_think(value):
    """OLLAMA_THINK: blank -> None (send nothing), true/false -> bool."""
    value = (value or "").strip().lower()
    if value in ("", "default"):
        return None
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    logger.warning(f"[llm_client] Ignoring unrecognised OLLAMA_THINK={value!r}; expected true or false")
    return None


# Thinking models (gemma4, qwen3, deepseek-r1, ...) reason before answering
# unless told not to, and that hidden reasoning is most of a call's cost: on
# gemma4 a one-line headline took ~800 tokens with it and ~15 without. Blank
# sends nothing, so Ollama's own default applies (thinking on for those
# models). "false" turns it off for every generate call made through this
# module. Only set it for a model that supports thinking: Ollama rejects the
# flag for models that don't.
OLLAMA_THINK = _parse_think(os.environ.get("OLLAMA_THINK", ""))

# How long to keep serving from the fallback host before re-probing whether the
# primary has come back online (issue #7's "detects that it comes online").
OLLAMA_PRIMARY_RECHECK_SECONDS = int(
    os.environ.get("OLLAMA_PRIMARY_RECHECK_SECONDS", "60")
)
# The reachability probe must stay short: a sleeping primary that never answers
# its SYN would otherwise stall behind a real call's full generate timeout.
_OLLAMA_PROBE_TIMEOUT = 5

# Shared host-health state so most calls skip a known-down primary instead of
# paying its connect timeout every time. A race here costs at most one extra
# probe, so no lock is needed.
_ollama_state = {"active": None, "next_primary_probe": 0.0}

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash-lite")
GEMINI_FAST_MODEL = os.environ.get("GEMINI_FAST_MODEL", "") or GEMINI_MODEL
GEMINI_EMBEDDING_MODEL = os.environ.get("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
GEMINI_MIN_INTERVAL_SECONDS = float(os.environ.get("GEMINI_MIN_INTERVAL_SECONDS", "0"))

_last_gemini_request_time = 0.0
_gemini_daily_quota_logged = False

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
# No default model name on purpose. This used to default to
# "llama-3.1-8b-instant", which Groq has since retired -- so the default sent
# every call to a model that 404s, and the failure surfaced as a generic
# generate error rather than a config problem. An unset value now reads as
# "not configured" via is_configured(), which fails once and legibly.
GROQ_MODEL = os.environ.get("GROQ_MODEL", "")
GROQ_FAST_MODEL = os.environ.get("GROQ_FAST_MODEL", "") or GROQ_MODEL
GROQ_HOST = os.environ.get("GROQ_HOST", "https://api.groq.com/openai/v1")

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "")
OPENROUTER_FAST_MODEL = os.environ.get("OPENROUTER_FAST_MODEL", "") or OPENROUTER_MODEL
OPENROUTER_HOST = os.environ.get("OPENROUTER_HOST", "https://openrouter.ai/api/v1")
# OpenRouter uses these purely for attribution on its public leaderboards; both
# are optional and sending neither is fine.
OPENROUTER_SITE_URL = os.environ.get("OPENROUTER_SITE_URL", "")
OPENROUTER_APP_NAME = os.environ.get("OPENROUTER_APP_NAME", "")


ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
# No default model, for the same reason as GROQ_MODEL: a baked-in name goes
# stale when the model is retired, and an unset one reads as "not configured".
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "")
ANTHROPIC_FAST_MODEL = os.environ.get("ANTHROPIC_FAST_MODEL", "") or ANTHROPIC_MODEL
ANTHROPIC_HOST = os.environ.get("ANTHROPIC_HOST", "https://api.anthropic.com/v1")
ANTHROPIC_VERSION = "2023-06-01"
# The Messages API requires max_tokens on every call, unlike the other
# providers here. 4096 is comfortably above the longest deep report; a
# response that hits it is truncated and logged rather than dropped.
ANTHROPIC_MAX_TOKENS = int(os.environ.get("ANTHROPIC_MAX_TOKENS", "4096"))


# ── Settings saved in the admin UI ──
# Everything above comes from the environment. Settings › LLM providers can
# also save these in the database (aggregator/config_store.py, keys encrypted);
# a saved value wins over the environment and a cleared one falls back to it.
# configure() rebinds the module globals, so callers keep reading
# llm_client.OLLAMA_HOST etc. exactly as before. EMBEDDING_PROVIDER and the
# embedding models stay environment-only: switching them means re-embedding.
OVERRIDABLE_SETTINGS = (
    "LLM_PROVIDER", "LLM_FAST_PROVIDER",
    "OLLAMA_HOST", "OLLAMA_FALLBACK_HOST", "OLLAMA_MODEL", "OLLAMA_FAST_MODEL",
    "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_FAST_MODEL",
    "GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_FAST_MODEL",
    "GROQ_API_KEY", "GROQ_MODEL", "GROQ_FAST_MODEL",
    "OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_FAST_MODEL",
)
CHAT_PROVIDERS = ("ollama", "anthropic", "gemini", "groq", "openrouter")
_ENV_DEFAULTS = {"LLM_PROVIDER": "ollama", "GEMINI_MODEL": "gemini-2.5-flash-lite"}

# Saved settings (news_fetcher/saved_settings.py) last applied by configure().
_applied_settings_version = 0


def _sync_config():
    """Re-apply the provider settings when the saved ones changed."""
    global _applied_settings_version
    version, overrides = saved_settings.snapshot()
    if version != _applied_settings_version:
        _applied_settings_version = version
        configure(overrides)


def configure(overrides=None):
    """Rebind the provider settings from the environment plus `overrides`
    ({name: value}; a missing name means "use the environment". A blank value
    stays blank: that is a saved key that can't be decrypted, which must not
    fall back to the environment)."""
    global LLM_PROVIDER, LLM_FAST_PROVIDER
    global OLLAMA_HOST, OLLAMA_FALLBACK_HOST, OLLAMA_MODEL, OLLAMA_FAST_MODEL
    global ANTHROPIC_API_KEY, ANTHROPIC_MODEL, ANTHROPIC_FAST_MODEL
    global GEMINI_API_KEY, GEMINI_MODEL, GEMINI_FAST_MODEL, _gemini_client
    global GROQ_API_KEY, GROQ_MODEL, GROQ_FAST_MODEL
    global OPENROUTER_API_KEY, OPENROUTER_MODEL, OPENROUTER_FAST_MODEL
    overrides = overrides or {}

    def get(name):
        if name in overrides:
            return str(overrides[name] or "").strip()
        return str(os.environ.get(name, _ENV_DEFAULTS.get(name, ""))).strip()

    old_hosts = (OLLAMA_HOST, OLLAMA_FALLBACK_HOST)
    old_gemini_key = GEMINI_API_KEY

    LLM_PROVIDER = get("LLM_PROVIDER").lower() or "ollama"
    # "main" is what Settings saves for "Same as main", so a saved choice can
    # undo an LLM_FAST_PROVIDER set in the environment.
    LLM_FAST_PROVIDER = get("LLM_FAST_PROVIDER").lower()
    if LLM_FAST_PROVIDER in ("", "main"):
        LLM_FAST_PROVIDER = LLM_PROVIDER
    OLLAMA_HOST = get("OLLAMA_HOST")
    OLLAMA_FALLBACK_HOST = get("OLLAMA_FALLBACK_HOST")
    OLLAMA_MODEL = get("OLLAMA_MODEL")
    OLLAMA_FAST_MODEL = get("OLLAMA_FAST_MODEL") or OLLAMA_MODEL
    ANTHROPIC_API_KEY = get("ANTHROPIC_API_KEY")
    ANTHROPIC_MODEL = get("ANTHROPIC_MODEL")
    ANTHROPIC_FAST_MODEL = get("ANTHROPIC_FAST_MODEL") or ANTHROPIC_MODEL
    GEMINI_API_KEY = get("GEMINI_API_KEY")
    GEMINI_MODEL = get("GEMINI_MODEL") or _ENV_DEFAULTS["GEMINI_MODEL"]
    GEMINI_FAST_MODEL = get("GEMINI_FAST_MODEL") or GEMINI_MODEL
    GROQ_API_KEY = get("GROQ_API_KEY")
    GROQ_MODEL = get("GROQ_MODEL")
    GROQ_FAST_MODEL = get("GROQ_FAST_MODEL") or GROQ_MODEL
    OPENROUTER_API_KEY = get("OPENROUTER_API_KEY")
    OPENROUTER_MODEL = get("OPENROUTER_MODEL")
    OPENROUTER_FAST_MODEL = get("OPENROUTER_FAST_MODEL") or OPENROUTER_MODEL

    # Forget state tied to the old values: the cached Gemini client holds
    # its key, and the host-health cache names hosts that may have changed.
    if GEMINI_API_KEY != old_gemini_key:
        _gemini_client = None
    if (OLLAMA_HOST, OLLAMA_FALLBACK_HOST) != old_hosts:
        _ollama_state["active"] = None
        _ollama_state["next_primary_probe"] = 0.0


def _openrouter_headers():
    headers = {}
    if OPENROUTER_SITE_URL:
        headers["HTTP-Referer"] = OPENROUTER_SITE_URL
    if OPENROUTER_APP_NAME:
        headers["X-Title"] = OPENROUTER_APP_NAME
    return headers


# Providers that speak the OpenAI `chat/completions` API. Adding one is a
# config entry, not a code path: any endpoint with that shape -- DeepSeek,
# OpenAI itself, Together, a local vLLM -- works by pointing *_HOST at it.
#
# Read through _openai_compatible_config() rather than directly, so tests can
# monkeypatch the module-level vars the way they already do for Ollama/Gemini.
OPENAI_COMPATIBLE_PROVIDERS = ("groq", "openrouter")


def _openai_compatible_config(provider):
    if provider == "groq":
        return {
            "base_url": GROQ_HOST,
            "api_key": GROQ_API_KEY,
            "model": GROQ_MODEL,
            "fast_model": GROQ_FAST_MODEL,
            "headers": {},
            "label": "Groq",
        }
    if provider == "openrouter":
        return {
            "base_url": OPENROUTER_HOST,
            "api_key": OPENROUTER_API_KEY,
            "model": OPENROUTER_MODEL,
            "fast_model": OPENROUTER_FAST_MODEL,
            "headers": _openrouter_headers(),
            "label": "OpenRouter",
        }
    return None


# Tiers accepted by generate_text(). "quality" is the default so any existing
# call site keeps using the main model until it is explicitly opted in.
TIER_QUALITY = "quality"
TIER_FAST = "fast"


def provider_for_tier(tier=TIER_QUALITY):
    """Which provider serves a given tier.

    The counterpart to model_for_tier(): that picks a model *within* a
    provider, this picks the provider itself. An unrecognized tier resolves to
    the quality provider, matching model_for_tier()'s degrade-to-quality rule.
    """
    _sync_config()
    return LLM_FAST_PROVIDER if tier == TIER_FAST else LLM_PROVIDER


def providers_in_use():
    """Distinct providers this install actually routes to, quality first.

    One entry for every existing install, since LLM_FAST_PROVIDER defaults to
    LLM_PROVIDER -- callers should render per-provider UI off this rather than
    off the tier count, or a single-provider setup shows two identical rows.
    """
    _sync_config()
    providers = [LLM_PROVIDER]
    if LLM_FAST_PROVIDER != LLM_PROVIDER:
        providers.append(LLM_FAST_PROVIDER)
    return providers

GEMINI_DEFAULT_TIMEOUT_SECONDS = int(os.environ.get("GEMINI_TIMEOUT_SECONDS", "60"))
_gemini_client = None


def _get_gemini_client():
    global _gemini_client
    if _gemini_client is None:
        from google import genai
        from google.genai import types
        _gemini_client = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options=types.HttpOptions(timeout=GEMINI_DEFAULT_TIMEOUT_SECONDS * 1000),
        )
    return _gemini_client


def is_configured(tier=TIER_QUALITY):
    """Whether the provider serving `tier` has enough config to be called.

    Provider-agnostic replacement for the old `if OLLAMA_HOST:` gates that
    decided whether an LLM-backed step should run at all.

    The tier argument matters under split routing: every current caller is a
    fast-tier call site (story grouping, topic classification), so checking
    the global provider would gate their work on a backend they never use.
    Defaults to quality so existing callers are unchanged.
    """
    _sync_config()
    provider = provider_for_tier(tier)
    if provider == "gemini":
        return bool(GEMINI_API_KEY)
    if provider == "anthropic":
        return bool(ANTHROPIC_API_KEY and ANTHROPIC_MODEL)
    if provider in OPENAI_COMPATIBLE_PROVIDERS:
        config = _openai_compatible_config(provider)
        # Both providers in this family require an explicit model name.
        # Neither has a default that stays valid -- provider catalogues change
        # under you (Groq retired the old llama-3.1-8b-instant default) -- so
        # an unset model must read as "not configured" rather than send an
        # empty or dead model name on every call.
        return bool(config["api_key"] and config["model"])
    return bool(OLLAMA_HOST and OLLAMA_MODEL)


def model_for_tier(tier=TIER_QUALITY):
    """Which model name the active provider uses for a given tier.

    Falls back to the quality model for an unrecognized tier so a typo degrades
    to the old behavior (slower but correct) instead of sending a bad model
    name the provider would reject."""
    _sync_config()
    fast = tier == TIER_FAST
    provider = provider_for_tier(tier)
    if provider == "gemini":
        return GEMINI_FAST_MODEL if fast else GEMINI_MODEL
    if provider == "anthropic":
        return ANTHROPIC_FAST_MODEL if fast else ANTHROPIC_MODEL
    if provider in OPENAI_COMPATIBLE_PROVIDERS:
        config = _openai_compatible_config(provider)
        return config["fast_model"] if fast else config["model"]
    return OLLAMA_FAST_MODEL if fast else OLLAMA_MODEL


def generate_text(prompt, timeout=30, tier=TIER_QUALITY):
    """Generate text with the active provider.

    `tier` selects between the main model and the optional faster one:
    TIER_FAST for high-volume mechanical calls whose output is a label, a
    yes/no, or a short headline; TIER_QUALITY (the default) for summaries and
    deep reports, where the larger model's output is what readers actually see.
    """
    _sync_config()
    provider = provider_for_tier(tier)
    model = model_for_tier(tier)
    if provider == "gemini":
        return _generate_text_gemini(prompt, timeout, model)
    if provider == "anthropic":
        return _generate_text_anthropic(prompt, timeout, model)
    if provider in OPENAI_COMPATIBLE_PROVIDERS:
        return _generate_text_openai_compatible(prompt, timeout, model, provider)
    return _generate_text_ollama(prompt, timeout, model)


def _probe_ollama_host(host):
    """Cheap reachability check (GET /api/tags) used by the fallback selector
    and the admin status surface. Kept short via _OLLAMA_PROBE_TIMEOUT."""
    if not host:
        return False
    try:
        response = requests.get(f"{host}/api/tags", timeout=_OLLAMA_PROBE_TIMEOUT)
        return response.status_code == 200
    except Exception:
        return False


def _ollama_host_hung(host):
    """True when the host accepts the connection but /api/tags never answers.

    A box that resumed or booted badly can keep port 11434 open while Ollama
    is frozen (2026-10-11: every call hung for 2 h 10 min). A read timeout
    after a successful connect is that state; a refused or timed-out connect
    is a box that is asleep or off.
    """
    if not host:
        return False
    try:
        requests.get(f"{host}/api/tags", timeout=_OLLAMA_PROBE_TIMEOUT)
    except requests.exceptions.ReadTimeout:
        return True
    except Exception:
        return False
    return False


def _ollama_host_candidates():
    """Ordered hosts to try for the next Ollama call, preferring the primary
    when it is known-good and the fallback otherwise.

    Steps (order matters):
    1. No fallback configured -> return just the primary, so behavior is
       identical to the old single-host code for anyone who never sets
       OLLAMA_FALLBACK_HOST.
    2. On first use, or while parked on the fallback past the recheck window,
       do ONE cheap probe of the primary. This avoids gambling a long generate
       timeout on a sleeping GPU box AND lets us auto-recover to the primary
       once it wakes.
    3. Return the preferred host first and the other as a last-resort retry.
    """
    primary = OLLAMA_HOST
    fallback = OLLAMA_FALLBACK_HOST
    if not fallback:
        return [primary]

    now = time.monotonic()
    active = _ollama_state["active"]
    if active is None or (
        active != "primary" and now >= _ollama_state["next_primary_probe"]
    ):
        _ollama_state["next_primary_probe"] = now + OLLAMA_PRIMARY_RECHECK_SECONDS
        active = _ollama_state["active"] = (
            "primary" if _probe_ollama_host(primary) else "fallback"
        )

    if active == "fallback":
        return [fallback, primary]
    return [primary, fallback]


def _mark_ollama_host_up(host):
    if host == OLLAMA_HOST:
        _ollama_state["active"] = "primary"
    elif host == OLLAMA_FALLBACK_HOST:
        # Stay parked on the fallback, but deliberately DON'T push
        # next_primary_probe forward. The re-probe deadline is a fixed
        # wall-clock timer set once when we enter fallback state (and only
        # rescheduled after an actual failed re-probe). Bumping it on every
        # successful fallback call would mean a busy job -- summaries/embeds
        # landing more often than the recheck interval -- keeps resetting the
        # timer so the primary is never re-probed mid-job, and a GPU box that
        # comes back partway through a long catch-up would go unnoticed until
        # the job goes idle. Leaving the deadline alone lets the recheck fire
        # on schedule regardless of load.
        _ollama_state["active"] = "fallback"


def _mark_ollama_host_down(host):
    # If the primary failed mid-request, park on the fallback and defer the next
    # primary probe rather than retrying the dead primary on every subsequent call.
    if host == OLLAMA_HOST and OLLAMA_FALLBACK_HOST:
        _ollama_state["active"] = "fallback"
        _ollama_state["next_primary_probe"] = (
            time.monotonic() + OLLAMA_PRIMARY_RECHECK_SECONDS
        )


# Inference-level health, set by the scheduler at each run checkpoint.
# /api/tags answering does not mean inference works: on 2026-09-28 the box
# resumed with HTTP, ARP and /api/tags all healthy while every embedding and
# generate call timed out, so every stage's gate passed and the run ground
# through 499+ timeouts for hours. While this flag is set, Ollama counts as
# down and calls fail fast -- the same additive-singleton fallback as an
# ordinary outage, in seconds rather than hours.
_INFERENCE_PROBE_TIMEOUT = 30
_INFERENCE_PROBE_ATTEMPTS = 2
_inference_state = {"wedged": False, "logged_skip": False}


def uses_ollama():
    """Whether any chat tier or embeddings are served by Ollama."""
    _sync_config()
    return "ollama" in providers_in_use() or EMBEDDING_PROVIDER not in ("gemini", "openai_compatible")


def probe_ollama_inference():
    """Make one real embedding call against each reachable Ollama host.

    True  -- some host embedded successfully.
    False -- a host answers HTTP but none can embed, or a host accepts the
             connection but never answers (inference wedged).
    None  -- no host answers at all (asleep or down), which the ordinary
             reachability checks already handle.
    """
    reachable = False
    for host in (OLLAMA_HOST, OLLAMA_FALLBACK_HOST):
        if not host:
            continue
        if not _probe_ollama_host(host):
            if _ollama_host_hung(host):
                logger.info(f"  [llm_client] {host} accepts connections but does not answer")
                reachable = True
            continue
        reachable = True
        for attempt in range(1, _INFERENCE_PROBE_ATTEMPTS + 1):
            try:
                response = requests.post(
                    f"{host}/api/embeddings",
                    json={"model": EMBEDDING_MODEL, "prompt": "health check"},
                    timeout=_INFERENCE_PROBE_TIMEOUT,
                )
                response.raise_for_status()
                if response.json().get("embedding"):
                    return True
            except Exception as e:
                logger.info(
                    f"  [llm_client] Inference probe {attempt}/{_INFERENCE_PROBE_ATTEMPTS} "
                    f"failed on {host}: {e}"
                )
    return False if reachable else None


def set_inference_wedged(wedged):
    _inference_state["wedged"] = bool(wedged)
    _inference_state["logged_skip"] = False


def inference_wedged():
    return _inference_state["wedged"]


def _ollama_request(kind, fn):
    """Run fn(host) against the preferred Ollama host, falling back to the other
    host on failure, and update the shared health state. Returns fn's result, or
    None if every candidate failed. `kind` is a label used only for logging."""
    if _inference_state["wedged"]:
        if not _inference_state["logged_skip"]:
            _inference_state["logged_skip"] = True
            logger.warning(
                "  [llm_client] Ollama inference is wedged -- skipping Ollama calls "
                "until the next health checkpoint"
            )
        return None
    for host in _ollama_host_candidates():
        if not host:
            continue
        try:
            result = fn(host)
        except Exception as e:
            logger.info(f"  [llm_client] Ollama {kind} error on {host}: {e}")
            _mark_ollama_host_down(host)
            continue
        _mark_ollama_host_up(host)
        if host == OLLAMA_FALLBACK_HOST and host != OLLAMA_HOST:
            logger.info(f"  [llm_client] Ollama {kind} served by fallback host {host}")
        return result
    return None


def _generate_text_ollama(prompt, timeout, model=None):
    if not OLLAMA_HOST and not OLLAMA_FALLBACK_HOST:
        return None

    model = model or OLLAMA_MODEL

    body = {"model": model, "prompt": prompt, "stream": False}
    if OLLAMA_THINK is not None:
        body["think"] = OLLAMA_THINK

    def _call(host):
        response = requests.post(
            f"{host}/api/generate",
            json=body,
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json().get("response", "").strip()

    return _ollama_request("generate", _call)


GEMINI_MAX_RETRIES = 2


def _parse_gemini_rate_limit(e):
    code = getattr(e, "code", None)
    status = getattr(e, "status", None)
    err_str = str(e)

    is_429 = (
        code == 429
        or status == "RESOURCE_EXHAUSTED"
        or "429" in err_str
        or "RESOURCE_EXHAUSTED" in err_str
    )
    if not is_429:
        return False, False, 0.0

    details = getattr(e, "details", None) or {}
    if isinstance(details, dict) and "error" in details:
        details = details["error"].get("details", [])
    if not isinstance(details, list):
        details = [details] if isinstance(details, dict) else []

    quota_ids = []
    retry_delay = None

    for item in details:
        if not isinstance(item, dict):
            continue
        for violation in item.get("violations", []):
            if isinstance(violation, dict) and "quotaId" in violation:
                quota_ids.append(str(violation["quotaId"]))
        if "quotaId" in item:
            quota_ids.append(str(item["quotaId"]))
        if "retryDelay" in item:
            retry_delay = item["retryDelay"]

    all_quota_str = " ".join(quota_ids) + " " + err_str

    is_daily = bool(
        re.search(r"per[_-]?day", all_quota_str, re.IGNORECASE)
        or "daily" in all_quota_str.lower()
        or "free tier quota exhausted" in all_quota_str.lower()
    )
    if is_daily:
        return True, True, 0.0

    delay_sec = 15.0
    if retry_delay is not None:
        if isinstance(retry_delay, (int, float)):
            delay_sec = float(retry_delay)
        elif isinstance(retry_delay, str):
            clean_delay = retry_delay.rstrip("s").strip()
            try:
                delay_sec = float(clean_delay)
            except ValueError:
                delay_sec = 15.0
        elif isinstance(retry_delay, dict):
            sec = retry_delay.get("seconds", 0)
            nanos = retry_delay.get("nanos", 0)
            delay_sec = float(sec) + float(nanos) / 1e9
    else:
        match = re.search(r'["\']?retryDelay["\']?:\s*["\']?([0-9]+(?:\.[0-9]+)?)\s*s?["\']?', err_str)
        if match:
            try:
                delay_sec = float(match.group(1))
            except ValueError:
                pass

    return True, False, delay_sec


def _generate_text_gemini(prompt, timeout, model=None, _attempt=0):
    global _last_gemini_request_time, _gemini_daily_quota_logged
    if not GEMINI_API_KEY:
        return None

    if GEMINI_MIN_INTERVAL_SECONDS > 0:
        elapsed = time.time() - _last_gemini_request_time
        if elapsed < GEMINI_MIN_INTERVAL_SECONDS:
            time.sleep(GEMINI_MIN_INTERVAL_SECONDS - elapsed)

    try:
        from google.genai import types
        _last_gemini_request_time = time.time()
        client = _get_gemini_client()
        timeout_ms = int(max(1, timeout or GEMINI_DEFAULT_TIMEOUT_SECONDS) * 1000)
        response = client.models.generate_content(
            model=model or GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                http_options=types.HttpOptions(timeout=timeout_ms),
            ),
        )
        text = (response.text or "").strip()
        _gemini_daily_quota_logged = False
        return text or None
    except Exception as e:
        is_429, is_daily, delay_sec = _parse_gemini_rate_limit(e)
        if is_daily:
            if not _gemini_daily_quota_logged:
                _gemini_daily_quota_logged = True
                logger.warning(
                    "  [llm_client] Gemini daily quota exhausted -- skipping retries and failing fast"
                )
            return None

        if is_429 and _attempt < GEMINI_MAX_RETRIES:
            wait_seconds = min(max(1.0, delay_sec), OPENAI_COMPATIBLE_MAX_RETRY_WAIT_SECONDS)
            logger.info(
                f"  [llm_client] Gemini per-minute rate-limited, retrying in {wait_seconds:.0f}s "
                f"({_attempt + 1}/{GEMINI_MAX_RETRIES})"
            )
            time.sleep(wait_seconds)
            return _generate_text_gemini(prompt, timeout, model=model, _attempt=_attempt + 1)

        logger.info(f"  [llm_client] Gemini generate error: {e}")
        return None


GROQ_MAX_RETRIES = 2
GROQ_MAX_RETRY_WAIT_SECONDS = 65
# Kept under the old Groq-specific names because the retry behavior and the
# tuning behind it are unchanged; they now apply to every OpenAI-compatible
# provider, which is what the 429 handling was always really about.
OPENAI_COMPATIBLE_MAX_RETRIES = GROQ_MAX_RETRIES
OPENAI_COMPATIBLE_MAX_RETRY_WAIT_SECONDS = GROQ_MAX_RETRY_WAIT_SECONDS


def _generate_text_openai_compatible(prompt, timeout, model, provider, _attempt=0):
    """One implementation of the OpenAI `chat/completions` shape, shared by
    every provider that speaks it.

    Groq and OpenRouter differ only in base URL, key and optional headers, so
    they are config rather than separate functions -- which is what makes "any
    OpenAI-compatible endpoint" work without new code.
    """
    config = _openai_compatible_config(provider)
    if not config or not config["api_key"]:
        return None
    model = model or config["model"]
    label = config["label"]
    headers = {"Authorization": f"Bearer {config['api_key']}", **config["headers"]}
    try:
        response = requests.post(
            f"{config['base_url'].rstrip('/')}/chat/completions",
            headers=headers,
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=timeout,
        )
        if response.status_code in (429, 502, 503, 504) and _attempt < OPENAI_COMPATIBLE_MAX_RETRIES:
            # A 429 from these providers is usually a per-minute window rather
            # than a hard quota -- Groq's free tier caps at 6,000 tokens/minute,
            # which a single large summary prompt can exceed on its own -- so
            # waiting it out works, unlike Gemini's per-day quota where a retry
            # is futile. 502/503/504 are transient unavailability (e.g. provider
            # overload, gateway drops, temporary restarts, or model loading).
            resp_headers = getattr(response, "headers", None) or {}
            default_wait = 15 if response.status_code == 429 else 2 * (_attempt + 1)
            wait_seconds = min(
                float(resp_headers.get("Retry-After", default_wait)) + 1,
                OPENAI_COMPATIBLE_MAX_RETRY_WAIT_SECONDS,
            )
            logger.info(f"  [llm_client] {label} returned HTTP {response.status_code}, retrying in {wait_seconds:.0f}s")
            time.sleep(wait_seconds)
            return _generate_text_openai_compatible(
                prompt, timeout, model, provider, _attempt=_attempt + 1
            )
        response.raise_for_status()
        text = response.json()["choices"][0]["message"]["content"]
        return (text or "").strip() or None
    except Exception as e:
        logger.info(f"  [llm_client] {label} generate error: {e}")
        return None


# Anthropic answers 529 when its API is overloaded, which like a 429 is
# transient and worth waiting out.
_ANTHROPIC_RETRY_STATUSES = (429, 529)


def _generate_text_anthropic(prompt, timeout, model=None, _attempt=0):
    """Anthropic's Messages API. Not OpenAI-compatible (different auth header,
    a required max_tokens, and content returned as a list of blocks), so it
    gets its own path rather than a config entry."""
    if not ANTHROPIC_API_KEY:
        return None
    model = model or ANTHROPIC_MODEL
    try:
        response = requests.post(
            f"{ANTHROPIC_HOST.rstrip('/')}/messages",
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": ANTHROPIC_VERSION,
            },
            json={
                "model": model,
                "max_tokens": ANTHROPIC_MAX_TOKENS,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=timeout,
        )
        if response.status_code in _ANTHROPIC_RETRY_STATUSES and _attempt < OPENAI_COMPATIBLE_MAX_RETRIES:
            wait_seconds = min(
                float(response.headers.get("retry-after", 15)) + 1,
                OPENAI_COMPATIBLE_MAX_RETRY_WAIT_SECONDS,
            )
            logger.info(
                f"  [llm_client] Anthropic returned {response.status_code}, "
                f"retrying in {wait_seconds:.0f}s"
            )
            time.sleep(wait_seconds)
            return _generate_text_anthropic(prompt, timeout, model, _attempt=_attempt + 1)
        response.raise_for_status()
        data = response.json()
        if data.get("stop_reason") == "max_tokens":
            logger.warning(
                f"  [llm_client] Anthropic response hit ANTHROPIC_MAX_TOKENS="
                f"{ANTHROPIC_MAX_TOKENS} and was truncated"
            )
        text = "".join(
            block.get("text", "")
            for block in data.get("content", [])
            if block.get("type") == "text"
        )
        return text.strip() or None
    except Exception as e:
        logger.info(f"  [llm_client] Anthropic generate error: {e}")
        return None


def _generate_text_groq(prompt, timeout, model=None, _attempt=0):
    """Retained as a named entry point: it predates the generalization and is
    referenced by existing tests and call sites."""
    return _generate_text_openai_compatible(prompt, timeout, model, "groq", _attempt=_attempt)


def _generate_text_openrouter(prompt, timeout, model=None, _attempt=0):
    return _generate_text_openai_compatible(prompt, timeout, model, "openrouter", _attempt=_attempt)


# Providers with no embedding endpoint at all. Kept separate from a plain
# "unknown value" so the warning can say *why* rather than just "unrecognized".
_NO_EMBEDDING_PROVIDERS = {
    "groq": "Groq serves no embedding models",
    "openrouter": "choose openai_compatible to use the OpenRouter host for embeddings",
    "anthropic": "Anthropic serves no embedding models",
}
_warned_embedding_providers = set()


def get_embedding(text):
    """Embed `text` with EMBEDDING_PROVIDER, falling back to Ollama.

    The fallback is deliberate and long-standing, but it used to be silent,
    which is a trap now that LLM_PROVIDER accepts providers that cannot embed:
    setting EMBEDDING_PROVIDER to match would quietly keep using Ollama's
    vectors while looking configured. Warn once per provider instead of
    per call -- this runs for every ingested article.

    Note that switching embedding providers for real is never just a config
    change: vectors from different models aren't comparable, so it needs a
    re-embed of the whole corpus (and a migration if the dimensions differ
    from Story.embedding's Vector(768)) or story grouping silently degrades.
    """
    _sync_config()
    if EMBEDDING_PROVIDER == "openai_compatible":
        return _get_embedding_openai_compatible(text)
    if EMBEDDING_PROVIDER == "gemini":
        return _get_embedding_gemini(text)
    if EMBEDDING_PROVIDER not in ("ollama", "") and EMBEDDING_PROVIDER not in _warned_embedding_providers:
        _warned_embedding_providers.add(EMBEDDING_PROVIDER)
        reason = _NO_EMBEDDING_PROVIDERS.get(
            EMBEDDING_PROVIDER, f"'{EMBEDDING_PROVIDER}' is not a recognized embedding provider"
        )
        logger.warning(
            "  [llm_client] EMBEDDING_PROVIDER=%s but %s -- using Ollama for embeddings. "
            "Set EMBEDDING_PROVIDER to ollama, gemini or openai_compatible.",
            EMBEDDING_PROVIDER, reason,
        )
    return _get_embedding_ollama(text)


def _get_embedding_openai_compatible(text):
    """Do not mix embedding spaces by failing over to a different model."""
    config = _openai_compatible_config("openrouter")
    headers = dict(config["headers"])
    if config["api_key"]:
        headers["Authorization"] = f"Bearer {config['api_key']}"
    payload = {"model": EMBEDDING_MODEL, "input": text}
    if EMBEDDING_SEND_DIMENSIONS:
        payload["dimensions"] = 768
    try:
        response = requests.post(
            config["base_url"].rstrip("/") + "/embeddings",
            headers=headers,
            json=payload,
            timeout=30,
        )
        response.raise_for_status()
        vector = response.json()["data"][0]["embedding"]
    except requests.HTTPError as exc:
        # Servers may echo private text or credentials. Only quote known diagnostics.
        if exc.response is None:
            logger.warning("  [llm_client] Embedding HTTP error without a response")
            return None
        excerpt = exc.response.text[:1024]
        detail = re.search(
            r"unsupported parameter|unknown field|not supported|extra inputs are not permitted|"
            r"invalid model|model not found|unauthorized|invalid api key|rate limit exceeded|dimensions",
            excerpt, re.IGNORECASE,
        )
        reason = detail.group() if detail else type(exc).__name__
        if "dimensions" in excerpt.lower() and reason.lower() != "dimensions":
            reason += " (dimensions)"
        logger.warning("  [llm_client] Embedding HTTP %s: %s", exc.response.status_code, reason)
        return None
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError) as exc:
        logger.warning("  [llm_client] Embedding request or response failed (%s)", type(exc).__name__)
        return None

    try:
        # A server may ignore dimensions. Never truncate or store a zero vector.
        if not isinstance(vector, list) or len(vector) != 768 or any(
            type(value) not in (int, float) for value in vector
        ):
            raise ValueError("expected 768 numeric values")
        norm = math.hypot(*vector)
        if not math.isfinite(norm) or not norm:
            raise ValueError("invalid embedding norm")
        return [value / norm for value in vector]
    except (ValueError, OverflowError) as exc:
        logger.warning("  [llm_client] Invalid OpenAI-compatible embedding: %s", exc)
        return None


def _get_embedding_ollama(text):
    if not OLLAMA_HOST and not OLLAMA_FALLBACK_HOST:
        return None

    def _call(host):
        response = requests.post(
            f"{host}/api/embeddings",
            json={"model": EMBEDDING_MODEL, "prompt": text},
            timeout=15,
        )
        response.raise_for_status()
        return response.json().get("embedding") or None

    return _ollama_request("embedding", _call)


def _get_embedding_gemini(text):
    if not GEMINI_API_KEY:
        return None
    try:
        import numpy as np
        from google.genai import types

        client = _get_gemini_client()
        response = client.models.embed_content(
            model=GEMINI_EMBEDDING_MODEL,
            contents=text,
            config=types.EmbedContentConfig(
                output_dimensionality=768,
                http_options=types.HttpOptions(timeout=30_000),
            ),
        )
        embedding = response.embeddings[0].values
        # gemini-embedding-001 does not auto-normalize truncated output the
        # way the model's native 3072-dim vectors are normalized, so an
        # output_dimensionality=768 result needs manual L2 renormalization.
        vec = np.array(embedding, dtype=float)
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec = vec / norm
        return vec.tolist()
    except Exception as e:
        logger.info(f"  [llm_client] Gemini embedding error: {e}")
        return None


# How long an OpenAI-compatible probe result is reused. The summarizer checks
# status before every call, so without this a run would add a GET per call.
_OPENAI_COMPATIBLE_PROBE_TTL = 30
_openai_compatible_probe_cache = {}


def _probe_openai_compatible(provider):
    """Whether an OpenAI-compatible endpoint actually answers (GET {base}/models).

    A configured key used to be taken as "up", but OPENROUTER_HOST can point at
    a server on the LAN (llama-server, vLLM) that is simply not running: on
    2026-11-08 the analyse-all step passed its status check while llama-server
    refused every call. Any HTTP answer except an auth refusal or a 5xx counts
    as up, so an endpoint without /models (404) or one rate-limiting us (429)
    is not reported down; a refused or timed-out connection is down.
    """
    config = _openai_compatible_config(provider)
    base = (config["base_url"] or "").rstrip("/")
    if not base:
        return False
    key = (base, config["api_key"])
    now = time.monotonic()
    cached = _openai_compatible_probe_cache.get(provider)
    if cached and cached[0] == key and now - cached[1] < _OPENAI_COMPATIBLE_PROBE_TTL:
        return cached[2]
    headers = dict(config["headers"] or {})
    if config["api_key"]:
        headers["Authorization"] = f"Bearer {config['api_key']}"
    try:
        response = requests.get(f"{base}/models", headers=headers, timeout=_OLLAMA_PROBE_TIMEOUT)
        online = response.status_code < 500 and response.status_code not in (401, 403)
    except Exception:
        online = False
    _openai_compatible_probe_cache[provider] = (key, now, online)
    return online


def _check_provider_status(provider):
    """Liveness for one named provider. Ollama and the OpenAI-compatible
    endpoints are probed over the network; Gemini and Anthropic have no cheap
    health endpoint, so a configured key is the best available signal."""
    if provider == "gemini":
        return bool(GEMINI_API_KEY)
    if provider == "anthropic":
        return bool(ANTHROPIC_API_KEY)
    if provider in OPENAI_COMPATIBLE_PROVIDERS:
        if not _openai_compatible_config(provider)["api_key"]:
            return False
        return _probe_openai_compatible(provider)
    return _check_ollama_status()


def check_llm_status(tier=TIER_QUALITY):
    """Whether the provider serving `tier` is reachable.

    Tier-aware because under split routing a partial outage is the *normal*
    steady state, not a fault: the Ollama box suspends itself after every run,
    so "cloud up, local asleep" happens between every pair of runs. A single
    boolean cannot express "summaries are fine, classification is down", and
    answering it globally would stop the whole pipeline for a backend that
    stage never uses.

    Defaults to quality so any caller not yet passing a tier is unchanged.
    """
    return _check_provider_status(provider_for_tier(tier))


def check_all_llm_status():
    """{provider: online} for each distinct provider in use -- one entry for a
    single-provider install, two when the tiers are split."""
    return {provider: _check_provider_status(provider) for provider in providers_in_use()}


def _check_ollama_status():
    # Online if EITHER host answers -- the fallback keeps AI features available
    # (and the sidebar dot green) while the primary is asleep.
    if _inference_state["wedged"]:
        return False
    for host in (OLLAMA_HOST, OLLAMA_FALLBACK_HOST):
        if host and _probe_ollama_host(host):
            return True
    return False


def ollama_host_status():
    """Which Ollama host is currently reachable, for the admin status surface.
    Probes the primary first so the reported role matches what real calls use."""
    _sync_config()
    if OLLAMA_HOST and _probe_ollama_host(OLLAMA_HOST):
        return {"online": True, "host": OLLAMA_HOST, "role": "primary"}
    if OLLAMA_FALLBACK_HOST and _probe_ollama_host(OLLAMA_FALLBACK_HOST):
        return {"online": True, "host": OLLAMA_FALLBACK_HOST, "role": "fallback"}
    return {"online": False, "host": None, "role": None}


def _provider_status_entry(provider, tier):
    """One provider's status, tagged with the tier it serves. Ollama carries
    host/role so a sleeping primary served by the fallback stays visible."""
    if provider == "ollama":
        entry = ollama_host_status()
    else:
        entry = {"online": _check_provider_status(provider), "host": None, "role": None}
    entry["provider"] = provider
    entry["tier"] = tier
    return entry


def llm_status_detail():
    """Status for the /ollama-status routes.

    `online`, `provider`, `host` and `role` are kept at the top level for the
    sidebar JS and anything else already reading this shape; `providers` is
    the per-backend list, one entry per *distinct* provider rather than per
    tier, so a single-provider install (every existing one) gets exactly one.

    Top-level `online` is the AND across providers: it drives a single
    summary indicator, where "something the pipeline needs is down" is the
    useful meaning.
    """
    _sync_config()
    tiers_by_provider = {LLM_PROVIDER: TIER_QUALITY}
    if LLM_FAST_PROVIDER != LLM_PROVIDER:
        tiers_by_provider[LLM_FAST_PROVIDER] = TIER_FAST

    providers = [
        _provider_status_entry(provider, tier)
        for provider, tier in tiers_by_provider.items()
    ]
    primary = providers[0]
    return {
        "online": all(entry["online"] for entry in providers),
        "provider": primary["provider"],
        "host": primary["host"],
        "role": primary["role"],
        "providers": providers,
    }


def llm_status_detail_public():
    """llm_status_detail() with host/role stripped from every entry.

    The /ollama-status route was unauthenticated until 2026-10-04 and now
    requires login, but keep stripping anyway: host/role would leak internal
    network details (a LAN IP, and which box is covering for which) into a
    response the browser caches and any page script can read.
    """
    detail = llm_status_detail()
    return {
        "online": detail["online"],
        "providers": [
            {"provider": e["provider"], "tier": e["tier"], "online": e["online"]}
            for e in detail["providers"]
        ],
    }
