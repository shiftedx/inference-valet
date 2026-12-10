"""Start Basalt's server with the Valet token; runs under Basalt's own Python (stdlib only)."""
import os
from pathlib import Path
import runpy
import site
import sys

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
