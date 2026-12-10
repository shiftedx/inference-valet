"""Configured engine profiles and the memory-guarded wrapper that owns their server.

Engine specifics live in ``backends/``; this module validates profile entries, starts
one engine through its backend, records verified ownership and enforces Valet's guards.
The file name, ``ninfer-owner.json`` and the process kinds are kept for compatibility
with servers started by earlier versions.
"""
import json
import os
import pathlib
import subprocess
import sys
import time

import psutil

import backends
from ai_config import CONFIG, STATE_DIR, api_key, profile_entries
from ai_idle import last_stop_ns
from ai_issues import write_json
from ai_profiles import safe_stem
from backends.base import launch_fingerprint, terminate_tree


ROOT = pathlib.Path(__file__).resolve().parent
OWNER = STATE_DIR / "ninfer-owner.json"
# Exit status and log prefix for a load the admission guard refused: not a failure.
DEFERRED_EXIT = 75
DEFERRED = "VALET-LOAD-DEFERRED: "
# After Valet's Stop, the launcher stops the engine (graceful first); the wrapper only backs it up.
STOP_HANDOFF_SECONDS = 15


def describe(key, entry, python):
    safe_stem(key)
    if not isinstance(entry, dict):
        raise ValueError("Engine profiles must be JSON objects")
    name = entry.get("engine", "ninfer")
    backend = backends.get(name)
    if backend is None or backend.EXTERNAL:
        raise ValueError(f"Unknown engine {name!r}: add a backend module or fix the profile's engine")
    exe, artifact = (pathlib.Path(entry[field]) for field in ("exe", "artifact"))
    if not exe.is_absolute() or not artifact.is_absolute():
        raise ValueError("Engine profiles require absolute executable and artifact paths")
    if backend.EXECUTABLE and exe.name.lower() != backend.EXECUTABLE.lower():
        raise ValueError(f"{backend.label_text} profiles require {backend.EXECUTABLE}")
    if backend.ARTIFACT_SUFFIXES and artifact.suffix.lower() not in backend.ARTIFACT_SUFFIXES:
        kinds = "/".join(suffix.lstrip(".").upper() for suffix in backend.ARTIFACT_SUFFIXES)
        raise ValueError(f"{backend.label_text} requires a {kinds} artifact")
    context, slots = entry["context"], entry.get("slots", 1)
    if type(context) is not int or context < 1 or type(slots) is not int or slots < 1:
        raise ValueError("Profile context and slots must be positive integers")
    backend.check_args(entry)
    backend.validate(entry)
    args = entry.get("args", [])
    label = backend.label(entry, context, slots)
    profile = dict(label=label, name=label, profile=key, engine=name, context=context, slots=slots,
                   model=entry["model"], exe=exe, artifact=artifact, args=args,
                   command=[str(python), str(__file__), key], cwd=str(ROOT))
    if settings := backend.settings(entry):
        profile[name] = settings
    return profile


def descriptors(python, issues=None):
    """Profiles from config; with ``issues``, a bad entry is reported there and skipped."""
    profiles = {}
    if issues is not None and "profiles" in CONFIG and "ninfer_profiles" in CONFIG:
        issues.append("config: both profiles and ninfer_profiles are set; ninfer_profiles is ignored")
    for key, entry in profile_entries(CONFIG).items():
        try:
            profiles[key] = describe(key, entry, python)
        except (ValueError, TypeError, KeyError) as exc:
            if issues is None:
                raise
            issues.append(f"{key}: {exc}")
    return profiles


def verify_assets(profile):
    backend = backends.resolve(profile["engine"])
    for key in ("exe", "artifact"):
        if not profile[key].is_file():
            raise ValueError(f"Missing {backend.label_text} {key}: {profile[key]}")
    backend.verify_assets(profile)


def owned_process():
    try:
        record = json.loads(OWNER.read_text())
        process = psutil.Process(record["pid"])
        if abs(process.create_time() - record["created"]) > .01:
            return None
        if pathlib.Path(process.exe()).resolve() != pathlib.Path(record["exe"]).resolve():
            return None
        backend = backends.for_record(record)
        return (process, record) if backend and backend.matching_record(record, process.cmdline()) else None
    except (OSError, ValueError, KeyError, psutil.Error):
        return None


def stop_owned(process, record):
    """Stop a verified owned server, graceful first when its backend supports it."""
    (backends.for_record(record) or backends.base.Backend()).stop(process, record)


def run(key):
    from ai_demand import Guard
    from ai_telemetry import host_hardware
    profile = descriptors(sys.executable)[key]
    backend = backends.get(profile["engine"])
    launch_stamp = int(os.environ["VALET_NINFER_STARTED"])

    def cancelled():
        return last_stop_ns(STATE_DIR) > launch_stamp

    verify_assets(profile)
    if owned_process():
        raise RuntimeError("An owned engine server is already running")
    guard = Guard()
    if reason := guard.load_reason():
        print(DEFERRED + reason, flush=True)
        return DEFERRED_EXIT
    if cancelled():
        return 0
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    secret = ""
    if profile_entries(CONFIG)[key].get("auth") or backend.AUTH == "required":
        secret = api_key(CONFIG)
        if not secret:
            raise ValueError(f"{backend.label_text} API authentication requires a Valet API token")
    options = guard.options
    launch = child = record = None
    emergency = handed_off = False
    try:
        launch = backend.launch(profile, STATE_DIR, secret)
        child = subprocess.Popen(launch.command, cwd=profile["exe"].parent, env={**os.environ, **launch.env})
        process = psutil.Process(child.pid)
        # The real process executable: an interpreter or launcher when command[0] is not the engine.
        record = dict(pid=child.pid, created=process.create_time(), profile=key, backend=backend.NAME,
                      exe=process.exe(), engine_exe=str(profile["exe"]), artifact=str(profile["artifact"]),
                      command=process.cmdline(), profile_sha256=launch_fingerprint(profile))
        record.update(backend.record(profile, process, launch))
        write_json(OWNER, record)
        low_since = None
        next_game_check = 0
        while child.poll() is None:
            if cancelled():
                handed_off = True
                return 0
            hardware = host_hardware()
            commit = hardware.get("commit_free_gib")
            ram = hardware["ram_free_gib"]
            now = time.monotonic()
            if now >= next_game_check:
                guard.sample()
                next_game_check = now + options["poll_seconds"]
                if guard.game_since is not None and now - guard.game_since >= options["grace_seconds"]:
                    print("Gaming priority: unloading the model", flush=True)
                    return 0
            # Unknown commit data is unknown, not low memory.
            low = ram < options["guard_min_ram_gib"] or (commit is not None and commit < options["guard_min_commit_gib"])
            low_since = (low_since if low_since is not None else now) if low else None
            if ((commit is not None and commit < options["guard_stop_commit_gib"])
                    or (low_since is not None and now - low_since >= options["guard_low_seconds"])):
                emergency = True
                raise RuntimeError(f"MEMORY GUARD: engine stopped, free RAM {ram:.2f} GiB, commit headroom {commit}")
            time.sleep(.5)
        return child.returncode
    finally:
        if child is not None and child.poll() is None:
            if handed_off:  # One graceful stop per Stop: Valet's own; never a concurrent second one.
                try:
                    child.wait(timeout=STOP_HANDOFF_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
            try:
                if child.poll() is None:
                    process = psutil.Process(child.pid)
                    if emergency or record is None or handed_off:
                        terminate_tree(process)
                    else:
                        backend.stop(process, record)
            except psutil.Error:
                pass
            child.wait(timeout=15)
        try:
            if record and json.loads(OWNER.read_text()) == record:
                OWNER.unlink()
        except (OSError, ValueError):
            pass
        for path in (launch.files + [launch.runtime] if launch else []):
            if path:
                pathlib.Path(path).unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
