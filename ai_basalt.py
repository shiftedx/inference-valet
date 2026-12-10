"""Basalt HTTP server adapter for Valet's managed native profiles."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import site
import sys
import tempfile


CONTEXT_RESERVE = 8
DEFAULT_OUTPUT_TOKENS = 32768

MODEL_OPTIONS = {
    "gpu", "vision", "reasoning-effort", "reasoning-budget-tokens",
    "temperature", "top-p", "top-k", "min-p",
}
ENGINE_OPTIONS = {
    "kv", "kv-resident", "resident-experts", "resident-budget-gib", "ram-reserve-mib",
    "vram-reserve-mib", "prefill", "ple-io", "pool-workers", "pool-affinity", "spec",
    "control-vector-scaled", "control-vector-layer-range", "cvec-mode", "cvec-dir",
}


def validate(entry):
    if not Path(entry.get("server_python", "")).is_absolute():
        raise ValueError("Basalt requires an absolute server_python path")
    if entry.get("server_site_packages") and not Path(entry["server_site_packages"]).is_absolute():
        raise ValueError("Basalt requires an absolute server_site_packages path")
    if Path(entry["artifact"]).suffix.lower() != ".basalt":
        raise ValueError("Basalt requires a .basalt model pack")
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
    if budget is not None:
        if (not isinstance(budget, dict) or budget.keys() != {"input_tokens", "output_tokens"}
                or any(type(tokens) is not int or tokens <= 0 for tokens in budget.values())
                or sum(budget.values()) + CONTEXT_RESERVE > entry["context"]):
            raise ValueError("Basalt token_budget must contain input_tokens and output_tokens that fit one slot")

    if entry.get("model_settings", {}).get("vision", "off") not in ("off", "dynamic"):
        raise ValueError("Managed Basalt vision must be off or dynamic")


def settings(entry):
    return {
        "server_python": entry["server_python"],
        "server_site_packages": entry.get("server_site_packages", ""),
        "model_settings": entry.get("model_settings", {}),
        "engine_settings": entry.get("engine_settings", {}),
        "staged_prefill": entry.get("staged_prefill", False),
        "token_budget": entry.get("token_budget"),
    }


def vision_enabled(profile):
    return profile["basalt"]["model_settings"].get("vision") == "dynamic"


def server_script(profile):
    return profile["exe"].parent.parent / "serve" / "server.py"


def verify_assets(profile):
    options = profile["basalt"]
    if not server_script(profile).is_file() or not Path(options["server_python"]).is_file():
        raise ValueError("Missing Basalt serving script or Python interpreter")
    if options["server_site_packages"] and not Path(options["server_site_packages"]).is_dir():
        raise ValueError("Missing Basalt serving dependencies")


def config(profile):
    options = profile["basalt"]
    return {
        "version": 2,
        "models": [{
            **options["model_settings"],
            "alias": profile["model"], "model": str(profile["artifact"]),
            "max-context": profile["context"], "parallel": profile["slots"],
            "slot-full-context": True, "fit-max-tokens": False,
        }],
        "engine": options["engine_settings"],
        "server": {"host": "127.0.0.1", "port": 8080, "image-remote-only": True},
    }


def command(profile, path):
    options = profile["basalt"]
    staging = ["--staged-prefill"] if options.get("staged_prefill") else []
    return [options["server_python"], str(Path(__file__)),
            options["server_site_packages"], str(server_script(profile)),
            *staging, "--engine-bin", str(profile["exe"]), "--config", str(path)]


def launch(profile, state_dir):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".json",
                                     prefix="basalt-run-", dir=state_dir, delete=False) as stream:
        path = Path(stream.name)
        json.dump(config(profile), stream, indent=2)
    return command(profile, path), path, {}


def fingerprint(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def matching_record(record, actual):
    return actual == record.get("command") and fingerprint(record["runtime_config"]) == record["runtime_sha256"]


def matching_profile(record, profile, actual):
    if not matching_record(record, actual):
        return False
    path = Path(record["runtime_config"])
    expected = command(profile, path)
    return (Path(actual[0]).resolve() == Path(expected[0]).resolve() and actual[1:] == expected[1:]
            and json.loads(path.read_text(encoding="utf-8")) == config(profile))


def ready(profile, fetch):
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


def telemetry(metrics, slots):
    live = metrics.get("live") or {}
    counts = live.get("slots") or {}
    return {**metrics, "live": {**live, "slots": slots,
                                "running": counts.get("active"),
                                "queued": counts.get("queue_depth")}}


if __name__ == "__main__":
    # Upstream accepts the key in its Python CLI only. Keep it out of the OS command line and config.
    secret = os.environ.pop("STRATA_API_KEY", "").strip()
    if not secret:
        raise SystemExit("Basalt authentication requires a Valet API token")
    packages, script, *arguments = sys.argv[1:]
    if arguments[:1] == ["--staged-prefill"]:
        os.environ["VALET_BASALT_STAGED_PREFILL"] = "1"
        arguments = arguments[1:]
    if packages:
        site.addsitedir(packages)
        # Windows native subprocesses resolve CUDA DLLs through PATH.
        cuda_bin = Path(packages) / "nvidia" / "cu13" / "bin" / "x86_64"
        if cuda_bin.is_dir():
            os.environ["PATH"] = str(cuda_bin) + os.pathsep + os.environ.get("PATH", "")
    sys.argv = [script, *arguments, "--api-key=" + secret]
    runpy.run_path(script, run_name="__main__")
