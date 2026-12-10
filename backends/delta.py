"""Delta DeepSeek generator (``ds41_generate.exe`` behind ``serve_ds41.py``); experimental."""
import pathlib

from backends._frontend import DeepSeekFrontend, Frontend


class Delta(DeepSeekFrontend):
    NAME = 'delta'
    LABEL = 'Delta'
    EXECUTABLE = 'ds41_generate.exe'
    RESERVED_ARGS = Frontend.RESERVED_ARGS - {'--pack', '--max-context', '--parallel'}
    FORBIDDEN_ENV = ('STRATA_API_KEY',)
    PATHS = ('server_python', 'server_script', 'tokenizer')
    SCRIPT = ('serve_ds41.py',)
    SCRIPT_DEPTH = 3
    STRUCTURED_OUTPUT = None
    STRICT_TOOL_SCHEMA = None

    def engine_args(self, profile):
        return ['-m', str(profile['artifact']), '--ctx', str(profile['context']), *profile['args']]

    def runtime_extra(self):
        return dict(max_tokens=32768, reasoning_effort='high', reasoning_budget_tokens=32768,
                    sampling=dict(temperature=1.0, top_p=1.0, top_k=64, min_p=0.0))

    def verify_assets(self, profile):
        super().verify_assets(profile)
        draft = profile[self.NAME].get('env', {}).get('STRATA_SERVE_DSPARK')
        if draft and not pathlib.Path(draft).is_file():
            raise ValueError('Missing Delta drafter')

    def vision(self, args):
        return '--vision' in args


backend = Delta()
