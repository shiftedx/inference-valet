"""Runtime adapter for the local provider, using the desktop's profile ownership rules."""
import contextlib
import pathlib
import threading
import time
from collections import deque

import psutil

import backends
from ai_capabilities import capabilities


def catalog(profiles, store):
    """Discovery metadata per profile; read-only, never loads a model."""
    result = {}
    for key, profile in profiles.items():
        backend = backends.resolve(profile["engine"])
        context = profile["context"]
        reserve = backend.CONTEXT_RESERVE
        ceiling = max(0, context - reserve)
        item = dict(profile)
        # Defaults describe independent slots; backends override what differs.
        item.update(kv_shared=False, kv_cache_tokens=context * profile["slots"], kv_cache_tokens_per_slot=context,
                    default_max_output_tokens=None, max_output_tokens=ceiling,
                    output_tokens_share_context=True, context_reserved_tokens=reserve, supports_vision=False)
        item.update(backend.metadata(key, profile, store, ceiling))
        item["input_modalities"] = ["text", "image"] if item["supports_vision"] else ["text"]
        item.update(capabilities(profile))
        result[key] = item
    return result


def active_profile(profiles, processes, listener_for, native_owner, fetch, strata_root):
    try:
        listener = listener_for(processes())
        if listener is None:
            return None
        if (native := native_owner()) and native[0] == listener:
            key = native[1]["profile"]
            return key if key in profiles and not backends.resolve(profiles[key]["engine"]).EXTERNAL else None
        for backend in backends.load().values():
            if backend.EXTERNAL and any(p["engine"] == backend.NAME for p in profiles.values()):
                key = backend.identify(profiles, listener, fetch, strata_root)
                if not listener.is_running() or listener_for([(listener, "strata-server")]) is None:
                    return None
                if key:
                    return key
        return None
    except (OSError, ValueError, KeyError, TypeError, psutil.Error):
        return None


def loaded_profile(profiles, processes, listener_for, native_owner, fetch, strata_root):
    """Report resident weights only after rechecking the owned listener and launch."""
    try:
        key = active_profile(profiles, processes, listener_for, native_owner, fetch, strata_root)
        if key is None:
            return None
        profile = profiles[key]
        backend = backends.resolve(profile["engine"])
        listener = listener_for(processes())
        if listener is None:
            return None
        if not backend.EXTERNAL:
            native = native_owner()
            if not native or native[0] != listener:
                return None
            if (pathlib.Path(profile["artifact"]).resolve() != pathlib.Path(native[1]["artifact"]).resolve()
                    or pathlib.Path(profile["exe"]).resolve() != pathlib.Path(native[1].get('engine_exe', native[1]["exe"])).resolve()):
                return None
            if not backend.matching_profile(native[1], profile, listener.cmdline()):
                return None
        if not backend.serving(profile, fetch):
            return None
        if not listener.is_running() or listener_for([(listener, "strata-server")]) != listener:
            return None
        return key
    except (OSError, ValueError, KeyError, TypeError, AttributeError, psutil.Error):
        return None


class ProfileUnavailable(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class ProfileRouter:
    """Share a loaded profile across requests; drain streams before switching."""
    def __init__(self, active, load=None, timeout=620):
        self.active = active
        self.load = load
        self.timeout = timeout
        self.condition = threading.Condition()
        self.queue = deque()
        self.inflight = 0
        self.profile = None

    def snapshot(self):
        """Read admitted and waiting inference counts without entering admission."""
        if not self.condition.acquire(False):
            return {'available': False, 'in_flight': None, 'queued': None}
        try:
            return {'available': True, 'in_flight': self.inflight, 'queued': len(self.queue)}
        finally:
            self.condition.release()

    @contextlib.contextmanager
    def use(self, key, profiles, load=True):
        """Admit one request for ``key``; with ``load=False`` an inactive profile is refused."""
        ticket = object()
        deadline = time.monotonic() + self.timeout
        with self.condition:
            self.queue.append(ticket)
            self.condition.notify_all()
            try:
                while self.queue[0] is not ticket or (self.inflight and self.profile != key):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ProfileUnavailable('model_wait_timeout', 'Timed out waiting for the requested model.')
                    self.condition.wait(remaining)
            except BaseException:
                self.queue.remove(ticket)
                self.condition.notify_all()
                raise
        # This ticket heads the queue, so nothing else is admitted while the backend is
        # checked or loaded; the lock stays free for snapshots and waiting deadlines.
        try:
            if self.active(profiles) != key:
                with self.condition:
                    busy = self.inflight
                if busy:
                    raise ProfileUnavailable('backend_changed', 'The backend changed during active requests. Retry when they finish.')
                if not load:
                    raise ProfileUnavailable('model_not_loaded', 'This profile is not loaded. Token counting never loads or switches models.')
                if self.load is None:
                    raise ProfileUnavailable('profile_inactive', 'Load this profile in Valet, then retry.')
                try:
                    result = self.load(key)
                except ProfileUnavailable:
                    raise
                except Exception as exc:
                    raise ProfileUnavailable('model_load_failed', 'Could not load the requested model. Check Valet diagnostics.') from exc
                if (result or {}).get('cancelled') or self.active(profiles) != key:
                    raise ProfileUnavailable('model_load_failed', 'The requested model did not become ready.')
            with self.condition:
                self.profile = key
                self.inflight += 1
        finally:
            with self.condition:
                self.queue.remove(ticket)
                self.condition.notify_all()
        try:
            yield
        finally:
            with self.condition:
                self.inflight -= 1
                self.condition.notify_all()
