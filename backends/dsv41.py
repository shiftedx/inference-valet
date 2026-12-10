"""Strata's native DeepSeek engine (``strata-dsv41.exe`` behind ``serve/server.py``)."""
from backends._frontend import DeepSeekFrontend


class StrataDeepSeek(DeepSeekFrontend):
    NAME = 'dsv41'
    LABEL = 'Strata DeepSeek'
    EXECUTABLE = 'strata-dsv41.exe'
    ENV_PREFIXES = ('STRATA_', 'DS4_')

    def runtime_extra(self):
        return dict(arch='deepseek41', max_tokens=32768, reasoning_effort='high', reasoning_budget_tokens=32768,
                    sampling=dict(temperature=1.0, top_p=1.0))


backend = StrataDeepSeek()
