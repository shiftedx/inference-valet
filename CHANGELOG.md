# Changes

## Unreleased

- Basalt 0.7+: write `max-running` for a profile's slots instead of `parallel`/`slot-full-context`, which 0.7 removed; 0.5.x keeps the old keys.
- Keep only tests with a recorded history of catching a regression (44 of 507), plus safety tests for process ownership and stop, authentication and request limits, game priority, install/uninstall, the backend contract and live-config compatibility.
- Add Basalt engine profiles (`engine: basalt`) with model/engine settings, control vectors, staged prefill and per-profile token budgets.
- Publish recommended input/output budgets separately from hard limits in model discovery.
- Record privacy-safe routing and backend service failures; diagnose empty inference output and interrupted streams.
- Move every engine into a `backends/` plugin behind one documented contract (`backends/base.py`, `backends/_template.py`); load extra plugins from the optional `backend_dirs` config list. Unknown engines and broken plugins are skipped and reported under `backend_issues` instead of stopping startup.
- Accept `profiles` (preferred over `ninfer_profiles`) and `api_key` (falling back to `strata_api_key`); `activity.comfyui_url` is preferred over `on_demand.comfyui_url` for observation. Existing configs keep working, and servers started by the previous version are still recognized as owned.
- Stop Basalt gracefully with `POST /unload` before terminating its verified process tree.
- Report an admission refusal at load time as a deferred load that retries later instead of a failure.
- Token counting never loads or switches models; a request for an inactive profile returns `409`. Model loads no longer hold the router lock, so waiting requests time out on schedule.
- Make memory-guard limits configurable (`on_demand.guard_min_ram_gib`, `guard_min_commit_gib`, `guard_stop_commit_gib`, `guard_low_seconds`; defaults unchanged).
- Behaviour change: when Windows commit data is unavailable, the memory guard now ignores commit headroom and checks free RAM only; previously it treated unknown commit as low memory and stopped the engine.
- Fix the stop stamp after a reboot: an earlier boot's stop no longer cancels or delays loads. `last-stop.txt` keeps its integer format for older readers; the boot is stored in `last-stop-boot.txt`.
- Stops send at most one graceful request, only to the verified owner of the listener, with a 5-second limit.
- Warn under `backend_issues` when both `profiles` and `ninfer_profiles` are set; a deferred load no longer records the same issue on every retry.
- Name the right interpreter when a non-Strata profile's Python is missing.
- Tests isolate config and state even without `AI_PROFILES_CONFIG`.

## 0.7.0

- Advertise JSON/schema formats, enforcement method, schema-validator availability, stream buffering, and separate strict tool-call guarantees per backend.
- Forward Infernix Responses generation and SSE without dropping schema or response-state fields.
- Manage separately installed Maya, Strata DeepSeek, and Delta engines with asset preflight, fixed listener/context contracts, verified ownership, and guarded descendant cleanup.
- Support explicit opt-in unloading for exact game executable paths; preserve manual Unload and restore preferences.
- Add status-text encoding and display-scale regressions.
- Fix the VERSION mismatch in the public source/archive and check version consistency across release metadata.
- Keep local profiles, credentials, runtime state, engine/model files, and host tuning out of the release.

## 0.6.0

- Add a read-only Model ID field and Copy button to API access; follow the selected profile and identify a different loaded profile.
- Refresh copied profile IDs across selection and display-scale changes without loading models or exposing API tokens.
- Export authenticated Prometheus gauges at `/metrics` and versioned JSON at `/v1/metrics` on Valet's existing local/LAN listeners.
- Share cached read-only sampling for throughput, TTFT, prefix reuse, draft acceptance, hardware, slots, profile budgets and bounded numeric-only recent requests.
- Distinguish provider/backend request counts and stale/unavailable values; preserve API authentication, LAN filtering, model admission and tuned profiles.
- Exclude prompts, completions, images, tool arguments, credentials and raw backend responses from exported telemetry.

## 0.5.0

- Show llama.cpp live prefill/output rates and bounded numeric-only request history with native timings, prefix reuse, draft acceptance and streamed time to first token.
- Preserve streamed responses when telemetry or storage fails; leave unavailable non-streaming TTFT and queue depth unknown.
- Support separately installed llama.cpp GGUF profiles with native DFlash2 arguments, asset preflight, authenticated ownership/lifecycle control, fixed slot context metadata and counter-only telemetry.
- Validate optional native chat-template override files before switching away from a running model.
- Route native Anthropic Messages and token-counting endpoints through Valet's existing profile loader and shared request queue.
- Accept Anthropic API-key authentication; retain protocol headers, streaming tool/thinking events, profile aliases, retry information and Anthropic error envelopes.
- Document Claude Code setup without changing model tuning or backend lifecycle rules.

## 0.4.1

- Advertise configured vision support and image input modalities in model discovery without loading models.
- Read provider bodies in bounded chunks and record redacted rejection reasons, byte counts and correlated request IDs; retain existing response semantics, body limit and inactivity timeout.
- Cover large valid JSON uploads, malformed framing and body timeouts with regression tests.
- Package optional native Strata diagnostics for unresolved/incomplete tool calls, with separate installation instructions and CPU/mock tests.
- Preserve external profile tuning and NInferEZ loaded-profile discovery.

## 0.4.0

- Serve an authenticated OpenAI-compatible Valet endpoint with dynamic profile loading and a shared local/LAN request queue; drain active streams before switching models.
- Advertise request context, shared or per-slot KV capacity, output limits and verified loaded-profile metadata for agent context budgeting.
- Fix overlapping dashboard controls and distinguish in-flight requests from occupied engine slots.
- Show backend-specific activity and loading labels while retaining Infernix and NInferEZ telemetry.
- Preserve external profiles, model caches, game admission and manual Unload controls.

## 0.3.2

- Discover and manage native Windows Infernix and NInferEZ model profiles alongside Strata.
- Show live inference telemetry and the expected idle restore backend and model.
- Preserve verified listener ownership, memory monitoring, and game admission across backend switches.

## Unreleased

- API access details: masked token field, eye reveal/hide and Copy; automatically mask when leaving the tab.

- Authenticate Strata telemetry, launch verification and unload requests; forward configured API keys through the backend environment.
- Graceful stop skips inaccessible native children while retaining launcher ownership, process identity and script provenance checks.

## 0.3.1

- Themed tray menu: shared colors, buttons, selected profiles, busy states.
- Keyboard navigation; monitor bounds; scrolling; outside-click dismissal.
- Long profile names: compact labels, agent/context details, hover tooltips.
- Hidden status: 10-second heartbeat; 80% fewer scheduled checks.
- Visible telemetry: 2-second refresh; immediate refresh on open.
- Game priority, cancellation, recovery and manual Unload preserved.

## 0.3.0

- Discover existing Strata profiles; no bundled model presets or machine-specific memory recommendations.

- Compact dashboard and tray controls; one Strata status beside the idle-restore controls.
- Aligned tabs, numeric readouts and profile settings; monitor-aware layout and tooltip dismissal.
- GPU core and memory clocks, memory activity, temperature, power limit and session average power during verified Strata activity. Unsupported readings remain unavailable.
- Safe setup, upgrade and removal procedures preserving external backends, profiles and saved settings.
- Sharper documentation screenshots captured at 2×.

Windows source distribution; Python 3.11+ with Tcl/Tk required. Install Strata and model files separately. Memory activity measures VRAM read/write busy time; the GiB meter shows capacity use. Strata average measures whole-GPU draw during verified activity and can include other GPU workloads.
