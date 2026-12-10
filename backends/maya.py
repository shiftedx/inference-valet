"""Project Maya DeepSeek frontend (``maya-ds4.exe`` behind ``serve/server.py``)."""
from backends._frontend import DeepSeekFrontend


class Maya(DeepSeekFrontend):
    NAME = 'maya'
    LABEL = 'Maya'
    EXECUTABLE = 'maya-ds4.exe'
    AUTH_ENV = 'MAYA_API_KEY'
    ENV_PREFIXES = ('MAYA_', 'DS4_')
    FRONTEND_ENGINE = 'maya'
    DEFAULT_OUTPUT_TOKENS = None   # Maya uses the remaining context when no cap is sent.

    def runtime_extra(self):
        return dict(reasoning_effort='high', thinking_budget=32768, fast_prefill=False,
                    sampling=dict(temperature=1.0, top_p=1.0))

    def ready(self, profile, fetch):
        status, health, slots = fetch('/v1/status'), fetch('/health'), fetch('/slots')
        return (status.get('service') == 'maya' and status.get('model') == profile['model']
                and status.get('context', {}).get('native') == profile['context']
                and status.get('concurrency', {}).get('serving') == 1
                and health.get('status') == 'ok' and health.get('unloaded') is False
                and len(slots) == 1 and slots[0].get('n_ctx') == profile['context'])

    def telemetry(self, fetch, sample):
        metrics, status = fetch('/metrics'), fetch('/v1/status')
        health = sample.get('health')
        loaded = bool(fetch('/slots')) and health is not None and health.get('unloaded') is False
        return metrics, {**status, 'loaded': loaded}


backend = Maya()
