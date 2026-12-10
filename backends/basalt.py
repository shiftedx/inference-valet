"""Basalt: the reference backend. Read this file next to backends/base.py.

Profile entry (config.json ``profiles``)::

    {"engine": "basalt", "label": "...", "exe": "<abs>/bin/basalt.exe",
     "artifact": "<abs>/model.basalt", "model": "<alias>", "context": 131072, "slots": 1,
     "auth": true, "server_python": "<abs>/python.exe", "server_site_packages": "<abs or empty>",
     "model_settings": {...}, "engine_settings": {...},
     "staged_prefill": false, "token_budget": {"input_tokens": N, "output_tokens": N}}
"""
import functools
import json
from pathlib import Path
import urllib.error

from backends._frontend import Frontend
from backends.base import HOST, PORT, Launch, local_request, owns_listener, write_runtime

CONTEXT_RESERVE = 8
DEFAULT_OUTPUT_TOKENS = 32768
UNLOAD_TIMEOUT = 5
LAUNCHER = Path(__file__).with_name('_basalt_launcher.py')
# Servers started by earlier Valet versions run this script path; they stay recognized.
LEGACY_LAUNCHER = Path(__file__).resolve().parents[1] / 'ai_basalt.py'

MODEL_OPTIONS = {
    "gpu", "vision", "reasoning-effort", "reasoning-budget-tokens",
    "temperature", "top-p", "top-k", "min-p",
}
ENGINE_OPTIONS = {
    "kv", "kv-resident", "resident-experts", "resident-budget-gib", "ram-reserve-mib",
    "vram-reserve-mib", "prefill", "ple-io", "pool-workers", "pool-affinity", "spec",
    "control-vector-scaled", "control-vector-layer-range", "cvec-mode", "cvec-dir",
}


# Frontend: Basalt is served by its Python interpreter (Valet records that real exe);
# the runtime config fingerprint is added to the ownership record.
class Basalt(Frontend):
    NAME = "basalt"
    LABEL = "Basalt"
    EXECUTABLE = "basalt.exe"
    ARTIFACT_SUFFIXES = (".basalt",)
    AUTH = "required"
    CONTEXT_RESERVE = CONTEXT_RESERVE
    RESPONSES = True
    STRUCTURED_OUTPUT = "grammar"
    TOOL_CALLING = True

    # Profile
    def validate(self, entry):
        if not Path(entry.get("server_python", "")).is_absolute():
            raise ValueError("Basalt requires an absolute server_python path")
        if entry.get("server_site_packages") and not Path(entry["server_site_packages"]).is_absolute():
            raise ValueError("Basalt requires an absolute server_site_packages path")
        staged = entry.get("staged_prefill", False)
        if type(staged) is not bool or (staged and entry.get("slots") != 2):
            raise ValueError("Basalt staged prefill requires a two-slot profile")
        if entry.get("args") or entry.get("auth") is not True:
            raise ValueError("Basalt requires Valet authentication and named profile settings")
        for name, allowed in (("model_settings", MODEL_OPTIONS), ("engine_settings", ENGINE_OPTIONS)):
            settings = entry.get(name, {})
            if not isinstance(settings, dict) or settings.keys() - allowed:
                raise ValueError(f"Invalid Basalt {name}")
        budget = entry.get("token_budget")
        if budget is not None and (
                not isinstance(budget, dict) or budget.keys() != {"input_tokens", "output_tokens"}
                or any(type(tokens) is not int or tokens <= 0 for tokens in budget.values())
                or sum(budget.values()) + CONTEXT_RESERVE > entry["context"]):
            raise ValueError("Basalt token_budget must contain input_tokens and output_tokens that fit one slot")
        if entry.get("model_settings", {}).get("vision", "off") not in ("off", "dynamic"):
            raise ValueError("Managed Basalt vision must be off or dynamic")

    def settings(self, entry):
        return {
            "server_python": entry["server_python"],
            "server_site_packages": entry.get("server_site_packages", ""),
            "model_settings": entry.get("model_settings", {}),
            "engine_settings": entry.get("engine_settings", {}),
            "staged_prefill": entry.get("staged_prefill", False),
            "token_budget": entry.get("token_budget"),
        }

    def verify_assets(self, profile):
        options = profile["basalt"]
        if not server_script(profile).is_file() or not Path(options["server_python"]).is_file():
            raise ValueError("Missing Basalt serving script or Python interpreter")
        if options["server_site_packages"] and not Path(options["server_site_packages"]).is_dir():
            raise ValueError("Missing Basalt serving dependencies")

    # Launch: a JSON runtime config, the token in the environment (the launcher moves it to the CLI).
    def launch(self, profile, state_dir, secret):
        if not secret:
            raise ValueError("Basalt API authentication requires a Valet API token")
        path = write_runtime(state_dir, "basalt", config(profile))
        return Launch(command(profile, path), {"STRATA_API_KEY": secret}, path)

    # Ownership
    def matching_profile(self, record, profile, actual):
        if not self.matching_record(record, actual):
            return False
        path = Path(record["runtime_config"])
        expected = command(profile, path)
        return (Path(actual[0]).resolve() == Path(expected[0]).resolve()
                and Path(actual[1]).resolve() in (LAUNCHER.resolve(), LEGACY_LAUNCHER) and actual[2:] == expected[2:]
                and json.loads(path.read_text(encoding="utf-8")) == config(profile))

    # Readiness and stop
    def ready(self, profile, fetch):
        health = fetch("/health")
        status = fetch("/v1/status")
        return (
            health.get("service") == status.get("service") == "basalt"
            and health.get("status") == "ok" and health.get("api_key") is True
            and (not vision_enabled(profile) or status.get("vision", {}).get("available") is True)
            and status.get("loaded") is True and status.get("model") == profile["model"]
            and status.get("context", {}).get("native") == profile["context"]
            and status.get("concurrency", {}).get("serving") == profile["slots"]
        )

    def stop(self, process, record):
        # Unload first so the engine releases GPU memory itself; Basalt answers "busy"
        # while a request runs, and a stuck or busy server falls back to terminate.
        # Only when this verified process holds the listener: never ask another app to unload.
        if owns_listener(process):
            try:
                local_request("/unload", {}, timeout=UNLOAD_TIMEOUT)
            except (OSError, ValueError, urllib.error.URLError):
                pass
        if process.is_running() and self.matching_record(record, process.cmdline()):
            super().stop(process, record)

    # Telemetry and provider
    def telemetry(self, fetch, sample):
        metrics = fetch("/metrics")
        live = metrics.get("live") or {}
        counts = live.get("slots") or {}
        metrics = {**metrics, "live": {**live, "slots": fetch("/slots"),
                                       "running": counts.get("active"), "queued": counts.get("queue_depth")}}
        return metrics, fetch("/v1/status")

    def metadata(self, key, profile, store, ceiling):
        budget = profile["basalt"].get("token_budget")
        output = budget["output_tokens"] if budget else DEFAULT_OUTPUT_TOKENS
        result = dict(supports_vision=vision_enabled(profile), default_max_output_tokens=min(output, ceiling))
        if budget:
            result.update(recommended_max_input_tokens=budget["input_tokens"],
                          recommended_max_output_tokens=budget["output_tokens"])
        return result

    def prepare_request(self, profile, path, payload):
        output = profile.get("default_max_output_tokens", DEFAULT_OUTPUT_TOKENS)
        if path == "/v1/chat/completions" and not {"max_completion_tokens", "max_tokens"} & payload.keys():
            payload["max_completion_tokens"] = output
        elif path == "/v1/responses":
            payload.setdefault("max_output_tokens", output)


def vision_enabled(profile):
    return profile["basalt"]["model_settings"].get("vision") == "dynamic"


def server_script(profile):
    return profile["exe"].parent.parent / "serve" / "server.py"


@functools.lru_cache(maxsize=None)
def pooled_slots(exe):
    """Basalt 0.7+ makes slots from its KV pool, capped by "max-running"; 0.5.x took "parallel" and
    "slot-full-context", which 0.7 passes to the engine as flags it refuses."""
    try:
        source = (Path(exe).parent.parent / "serve" / "config.py").read_text(encoding="utf-8")
    except OSError:
        return False
    return '"max-running"' in source


def config(profile):
    options = profile["basalt"]
    slots = ({"max-running": profile["slots"]} if pooled_slots(str(profile["exe"]))
             else {"parallel": profile["slots"], "slot-full-context": True})
    return {
        "version": 2,
        "models": [{
            **options["model_settings"],
            "alias": profile["model"], "model": str(profile["artifact"]),
            "max-context": profile["context"], **slots, "fit-max-tokens": False,
        }],
        "engine": options["engine_settings"],
        "server": {"host": HOST, "port": PORT, "image-remote-only": True},
    }


def command(profile, path):
    options = profile["basalt"]
    staging = ["--staged-prefill"] if options.get("staged_prefill") else []
    return [options["server_python"], str(LAUNCHER),
            options["server_site_packages"], str(server_script(profile)),
            *staging, "--engine-bin", str(profile["exe"]), "--config", str(path)]


backend = Basalt()
