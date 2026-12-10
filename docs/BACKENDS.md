# Backends

Valet runs one inference engine at a time on loopback port 8080. Each engine is a small
Python plugin in `backends/`; Valet keeps everything that must behave the same for every
engine: verified process ownership, game and resource admission, the memory guard,
recovery limits, provider authentication and the request queue.

| Engine | `engine` value | Module |
|---|---|---|
| Basalt (reference) | `basalt` | `backends/basalt.py` |
| llama.cpp | `llamacpp` | `backends/llamacpp/` |
| Infernix / NInferEZ | `infernix` / `ninfer` | `backends/infernix.py`, `backends/ninfer.py` |
| Project Maya, Strata DeepSeek, Delta | `maya` / `dsv41` / `delta` | `backends/maya.py`, `backends/dsv41.py`, `backends/delta.py` |
| External Strata deployment | `strata` | `backends/strata/` |

## Profiles

Register engine profiles under `profiles` in the local `config.json` (the older
`ninfer_profiles` key is still read when `profiles` is absent). Each named entry supplies
`engine`, `label`, absolute `exe` and `artifact` paths, `model` (the API alias), `context`,
`slots`, optional `auth: true` and optional engine `args`. Engine-specific fields are
documented per engine below.

- The API token is `api_key` (falling back to `strata_api_key`, then the `STRATA_API_KEY`
  environment variable). Backends receive it through a file or the environment, never argv.
- An entry with an unknown `engine` or invalid fields is skipped; Valet still starts and
  lists the problem under `backend_issues` in `ai-launcher.py --diagnose`.
- Memory guard limits for a running engine are configurable under `on_demand`:
  `guard_min_ram_gib` (4), `guard_min_commit_gib` (2), `guard_stop_commit_gib` (1) and
  `guard_low_seconds` (3). Unknown commit data is not treated as low memory.

## The backend contract

A backend module exposes `backend = Engine()`, where `Engine` subclasses
`backends.base.Backend`. The full hook list with defaults is the docstring of
[`backends/base.py`](../backends/base.py).

| Hook | Required | Default |
|---|---|---|
| `NAME` | yes | profile `engine` value; unique |
| `command(profile)` or `launch(profile, state_dir, secret)` | yes | argv serving the profile on `HOST:PORT` |
| `LABEL`, `EXECUTABLE`, `ARTIFACT_SUFFIXES`, `RESERVED_ARGS` | no | any executable/artifact; listener/context flags always reserved |
| `AUTH` | no | `optional`; `required` or `unsupported` |
| `validate`, `settings`, `label`, `verify_assets` | no | `args` check, no extra fields, standard label, no preflight |
| `credentials(profile, secret, state_dir)` | no | refuse `auth: true` |
| `record`, `matching_record`, `matching_profile` | no | exact recorded command line plus a profile fingerprint |
| `ready`, `serving` | no | ready once `/v1/models` lists the model |
| `stop(process, record)` | no | terminate the verified process tree |
| `telemetry(fetch, sample)` | no | `/metrics` and `/v1/status` |
| `metadata`, `prepare_request`, `CONTEXT_RESERVE`, capability flags | no | independent slots, unchanged requests, unknown capabilities |
| `EXTERNAL` | Strata only | `False`; marks the external-deployment paths core keeps for Strata |

Rules every backend keeps:

- Never put the API token in the command line; use `credentials()` or `Launch.env`.
- `stop()` receives a process Valet has already verified as owned. Send a graceful request
  only when `owns_listener(process)` is true, and re-check `matching_record()` before
  terminating. Valet sends one graceful stop per Stop.
- Valet records the started process's real executable and command line. When `command[0]`
  is an interpreter or launcher, that process must be the one holding the listener.
- `matching_record()` must not accept a process because of its name or port alone.
- Hooks must not load a model, write to the engine's install or change its tuning.

## Write a backend

1. Copy [`backends/_template.py`](../backends/_template.py) to `backends/<name>.py`, or to a
   folder of your own listed in config: `"backend_dirs": ["C:/ValetPlugins"]`. Bundled
   backends win a name clash; a plugin that fails to import is reported, not fatal.
2. Set `NAME`, implement `command()` and, if the engine accepts a token, `credentials()`.
   Add `RESERVED_ARGS` for every flag Valet controls (context, slots, model, port).
3. Add a profile with `"engine": "<name>"` under `profiles` and reopen Valet.
4. Check it without loading a model: `ai-launcher.py --list` shows the profile and
   `ai-launcher.py --diagnose` lists `backends` and any `backend_issues`.
5. `backends.base.check(backend)` returns contract errors. Loading and inference are a separate live check.

## Basalt

- Register `engine: "basalt"` with Basalt's `exe`, a `.basalt` artifact, `auth: true`, an
  absolute `server_python`, and optional `server_site_packages`, `model_settings`,
  `engine_settings`, `staged_prefill` and `token_budget`. Profile `args` are not accepted.
  Valet starts Basalt through `backends/_basalt_launcher.py` and passes the token in
  `STRATA_API_KEY`.
- Unloading first asks Basalt to `POST /unload`, then stops the verified process tree.
  A server started by an earlier Valet version is still recognized as owned.

## Existing Strata deployment

- Install Strata and models separately; Valet does not supply engine or model presets.
- Point `strata_root` at the deployment containing `Strata/` and `profiles/`.
- Install managed scripts: `launch_strata_profile.py`, `stop_strata_profile.py`, `managed_strata_server.py`.
- Python: `Strata/.venv/Scripts/python.exe`, or an explicit `strata_python` override.
- Profiles: discover executable `profiles/<name>.json`; ignore shared-settings/support JSON.
- Managed JSON requires `exe`, `model_name` (or `model`) and an `args` list containing `--max-context`; `parallel` is optional. Keep upstream model/runtime paths valid.
- Use the deployment's existing model paths, context, concurrency and generation settings.
- HTTP: `/health`, `/v1/models`, `/v1/status`, `/metrics`; default port `8080`.
- Manual **Load model** / **Switch model**: start the selected profile, then `POST /load` on the verified managed listener; wait for loaded status, context and concurrency before reporting Ready. Surface admission/load failures.
- Automatic on-demand restore/recovery: restore the unloaded listener; load on the next admitted request.
- Authenticated Strata: set `api_key` (or the older `strata_api_key`) in Valet's local `config.json` (or `STRATA_API_KEY` in the environment). Valet authenticates telemetry and passes the key to the backend through its environment. View or copy the masked token in the dashboard details → API access tab. Restart Valet after changing it; managed scripts must forward `STRATA_API_KEY` to Strata.

## NInfer and Infernix

- Register an installed Windows runtime under `profiles` in local `config.json`. Each named entry supplies `engine`, `label`, `exe`, `artifact`, `model`, `context`, `slots` and optional engine `args`.
- Reopen Valet to discover the entry. Select it from the same model picker as Strata. Its runtime and artifact paths must be absolute.
- Valet owns one listener on port 8080. NInfer-family profiles bind to loopback, load when selected, and use **Restore when idle**. Strata profiles can restore an unloaded listener and load on request.
- Set `auth: true` on an Infernix profile to reuse Valet's configured API token. NInferEZ profiles use the loopback listener without token forwarding.
- Infernix dashboard telemetry uses `/metrics?format=json`. NInferEZ uses `/stats` for live rates and request counts. Completed-request timings require Infernix's JSON history.
- Check the restore target in Valet or run `python ai-launcher.py --diagnose` and read `auto_load`. `--list` shows the backend, model and context for each profile.
- Model starts check the configured GPU and game admission rules. The native process monitor unloads on sustained low memory or game activity.

## Profile discovery

- Add a compatible profile to the external `profiles/` directory; restart Valet to discover it.
- Omit `enabled_profiles` to discover all compatible profiles; use filename stems to restrict the list.
- Missing profiles leave loading/editing unavailable until a compatible deployment is configured.
- Older saved profile IDs remain compatible; new installations need no source-code profile mapping.
- Profile labels: `<state_dir>/profile-names.json`; backups: `<state_dir>/profile-backups/`.
- Profile saves preserve unexposed fields and back up originals; changes apply on the next launch.
- Preserve verified process ownership; never terminate unrelated port users.
- Validate: `.\.venv\Scripts\python.exe ai-launcher.py --list`.

## llama.cpp GGUF profiles

- Install an official Windows CUDA llama.cpp runtime separately, including its matching CUDA runtime DLLs. Valet does not download, convert or quantize weights.
- Add an entry under `profiles` with `engine: "llamacpp"`, an absolute `exe` pointing to `llama-server.exe`, an absolute GGUF `artifact`, `label`, `model` (the API alias), `context`, `slots`, and `auth: true`. Keep model files and host tuning in local config, outside the application repository.
- This adapter initially advertises text input only. It uses the existing verified process ownership, game/resource admission, manual Unload, idle restore and model-switch draining controls.
- Managed arguments bind loopback port 8080, set the alias and slot count, enable read-only slot telemetry, and disable unified KV. `context` is per slot; native `--ctx-size` is `context × slots`. Discovery reports independent slot capacities, not an inflated per-request context. The backend's live capacity must match before Valet reports Ready/loaded.
- Optional `args` carry native settings. DFlash2 uses `--spec-type draft-dflash`, `--spec-draft-model <absolute GGUF path>`, `--spec-draft-ngl <layers>` and `--spec-draft-n-max <tokens>`. Use a build with DFlash2 support and a compatible drafter. Missing draft files fail preflight before the existing model is stopped.
- The embedded chat template must support the client's history format. Agent clients can send system turns later in a conversation. A compatible override can be supplied with `--chat-template-file <absolute path>`; missing files fail preflight. Preserve turn roles/order and verify unchanged rendering for previously supported histories. Valet does not rewrite messages to work around a model template's restrictions.
- Set `--n-predict` for the fallback output limit and `--reasoning-budget` for thinking. Both consume the request context. Cache formats, batching, draft length and sampling are native llama.cpp settings; Infernix tuning flags are not interchangeable.
- `auth: true` writes the existing Valet token to a temporary API-key file and removes it when the child exits. The token is not put in process arguments. Native model/listener/context/authentication overrides are reserved for Valet.
- Chat Completions, Responses, Anthropic Messages and token counting route through the same Valet provider/profile queue. Native errors and streams are preserved. Queue depth remains unavailable. Live output/prefill rates use slot-counter deltas and reset when the process or task changes.
- Completed Chat Completions, Responses and Messages requests through Valet populate dashboard/history from native timings: prefill/decode speeds, input/output tokens, prefix reuse and draft acceptance. Streamed TTFT measures admission-to-first text, reasoning or tool delta; non-streaming TTFT remains unknown. Token counting is excluded. Direct backend clients have live slot telemetry but no Valet request history.
- History retains at most 100 numeric-only records in `llamacpp-performance.json` under the configured state directory; the dashboard shows the newest 12. It survives a dashboard restart for the same backend PID/creation time and resets for a different backend instance. Prompts, completions, reasoning, tool arguments and credentials are not recorded. Missing timings stay unavailable; telemetry/storage errors do not fail inference.
- Reopen Valet only when it is safe to interrupt the provider. Adding files or preparing a config fragment does not activate a profile. GPU memory fit, draft acceptance, latency and quality require a separate live test after the running workload finishes.

See the [native server reference](https://github.com/ggml-org/llama.cpp/tree/master/tools/server) and the drafter publisher's instructions for build compatibility. A successful CLI/help or mock test does not establish GPU load/performance readiness.

## Read-only activity

- See [Activity semantics](ACTIVITY.md); verify Strata listener identity before attribution.
- Configure optional `activity.comfyui_url` with a loopback ComfyUI base URL; observe `GET /queue` only.
- Observation does not change admission policy or release retained ComfyUI models.

### Valet provider

- Base URL: `http://127.0.0.1:8079/v1`. Use the Valet API token as the bearer key.
- For LAN access, set `provider_lan` to the host IPv4 address with its subnet prefix and `on_demand.listen_host` to `127.0.0.1`. Valet serves the LAN address on port `8080`, accepts only peers in its subnet by default, and keeps Strata on loopback. Set `provider_lan_clients` to an explicit list of allowed IPv4 subnets to include other trusted LAN segments. Restart both Valet and the managed Strata listener after changing the bind addresses.
- Open Valet with an API token configured, or run `run.cmd --serve-api` for a standalone listener.
- `GET /v1/models` lists configured profiles. `GET /v1/models/{id}` returns one profile. Select its ID as the model in your client.
- Dashboard details → API access → Model ID → Copy copies the selected Valet profile ID. A note identifies a different loaded profile; copying never loads or switches models.
- Model metadata: `context_length` is the native per-request context window. The rendered prompt, generated tokens and `context_reserved_tokens` must fit within it. `parallel_slots` is configured serving concurrency.
- `kv_cache_tokens` is total logical live-session KV capacity. `kv_shared: true` means one pool shared by all requests (NInfer/Infernix); never multiply it by `parallel_slots`. For Strata, Basalt and llama.cpp, `kv_shared: false` and `kv_cache_tokens_per_slot` describe independent slots; total capacity is slot capacity × slots. These are logical capacities, not GPU residency or a guarantee that parked conversations remain cached.
- `default_max_output_tokens` is the fallback when a client omits its limit on Chat Completions or Responses. `max_output_tokens` is the absolute output ceiling before deducting the rendered prompt. `output_tokens_share_context: true` means the prompt reduces that ceiling. The ceiling already excludes `context_reserved_tokens`. Basalt and Strata reserve eight tokens. Thinking tokens count toward output. Unknown defaults or automatic KV capacities are `null`.
- Optional Basalt profile setting `token_budget` accepts `input_tokens` and `output_tokens`. Valet publishes them as `recommended_max_input_tokens` and `recommended_max_output_tokens` and uses the output recommendation as the default. An explicit output limit can use any available room in the shared window. Count the rendered chat template, tool results and image tokens against the input budget.
- `supports_tool_calling`, `input_modalities` and `structured_output` describe available request capabilities. The structured-output object lists formats, constraint method and endpoint-specific request fields.
- Example: Infernix can report 131072 request context, 262144 shared KV, 6 slots, 32768 default output, and 131072 output ceiling. Four requests share the 262144 pool; six full 128K requests cannot all remain resident. Choose an actual output allowance and leave headroom when dividing the pool among active agents.
- `loaded` is a live, verified resident-profile snapshot. An unloaded lazy Strata listener, unavailable health, or a mismatched native launch reports `false`. Discovery is read-only and never triggers a load. List and single-model endpoints return the same metadata.
- OpenAI defines the model discovery envelope. Context and profile fields are Valet extensions. For clients that ignore them, enter the advertised context limit in the client settings.
- Send the requested profile ID to `POST /v1/chat/completions` or `POST /v1/responses` on backends that support it. Valet loads an inactive profile, waits for readiness, then forwards the request. Allow up to 620 seconds for loading or waiting behind another model's requests.
- Same-profile requests run concurrently. Model switches wait for existing Valet requests and streams to finish; local and LAN endpoints share the queue. Manual Unload still cancels startup.
- Backend model IDs are accepted when active or unambiguous. Use a profile ID to select context/slot variants. Unknown IDs and unsupported endpoints never trigger a load. Load failures return `503 model_load_failed`; queue timeouts return `503 model_wait_timeout`. A running Strata listener can still warm on demand under its existing guards.

### Dashboard metrics

| GET | Format |
|---|---|
| `/metrics` | Prometheus text 0.0.4, `valet_` gauges, base units |
| `/v1/metrics` | JSON, schema `inference-valet.metrics/1` |

- Use the provider root (`http://127.0.0.1:8079` or the configured LAN listener), the existing bearer token or `x-api-key`, and the existing LAN allowlist.
- Read only; never loads or switches models. One cached collector shared by both listeners/formats; refreshes at most once per two seconds. Scrape every 10–15 seconds.
- Exposes profile/context/shared-KV capacity/output limits, GPU/CPU/RAM/power, live and last prefill/decode rates, TTFT, prefix reuse, draft acceptance, backend/provider request counts, slot context use, and up to 12 numeric-only recent requests in JSON.
- Provider admitted/queued counts and backend running/queued counts are separate. Configured KV capacity is not current GPU residency or free KV space.
- Unknown JSON values are `null`; unavailable Prometheus samples are omitted. `available`, `stale`, `age_seconds` and `sampled_at` identify freshness. Failed collection retains the last snapshot marked stale with `collection_failed`, without exception text.
- No prompts, completions, images, tool arguments, credentials, client identifiers, process identifiers, paths or raw backend responses. Request history is not exported as Prometheus labels or cumulative counters.
- Data availability follows the backend; llama.cpp queue depth and unsupported cache counters remain unknown. A cached snapshot is not a benchmark or quality check.

```powershell
$headers = @{ Authorization = "Bearer $env:VALET_API_KEY" }
Invoke-RestMethod http://127.0.0.1:8079/v1/metrics -Headers $headers
```

```yaml
scrape_configs:
  - job_name: inference-valet
    scrape_interval: 15s
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials_file: /run/secrets/valet_api_token
    static_configs:
      - targets: ['valet-host:8080'] # Configured Valet LAN listener
```

Example series: `valet_performance_decode_tokens_per_second`, `valet_performance_last_ttft_seconds`, `valet_performance_draft_acceptance_ratio`, `valet_hardware_gpu_memory_used_bytes`, `valet_provider_in_flight`, `valet_telemetry_up`.

### Claude Code / Anthropic Messages

Valet also routes `POST /v1/messages` and `POST /v1/messages/count_tokens` to the selected backend's native Anthropic API. Use a Strata or NInfer-family runtime that implements these endpoints; Valet does not translate Messages into Chat Completions. The same admission, profile loading, request queue and stream-draining rules apply. Token counting never loads or switches models: it is answered by the resident profile, and a request for another profile returns `409` with `x-should-retry: false`.

Use the **root** URL for Anthropic clients, without `/v1`. The token is the same Valet API token shown under API access. Both `Authorization: Bearer ...` and `x-api-key` authenticate requests. For example, in the PowerShell session that starts Claude Code:

```powershell
$env:ANTHROPIC_BASE_URL = 'http://127.0.0.1:8079'
$env:ANTHROPIC_AUTH_TOKEN = '<your Valet API token>'
$env:ANTHROPIC_MODEL = '<profile ID from /v1/models>'
$env:ANTHROPIC_DEFAULT_OPUS_MODEL = $env:ANTHROPIC_MODEL
$env:ANTHROPIC_DEFAULT_SONNET_MODEL = $env:ANTHROPIC_MODEL
$env:ANTHROPIC_DEFAULT_HAIKU_MODEL = $env:ANTHROPIC_MODEL
claude --model $env:ANTHROPIC_MODEL
```

For a remote client use the configured LAN Valet root on port 8080. Pinning the model aliases keeps foreground and background requests on the intended profile. Unknown Claude cloud IDs are not silently mapped to a local model. Claude Code's automatic discovery can filter out non-Claude profile IDs; select the profile explicitly using these model variables. Check its configured context/output budgets against Valet's discovery metadata; the local model retains its own capabilities and quality settings.

Messages bodies, including system/cache hints, image blocks, thinking configuration, tools, tool-use history and tool results, are forwarded with only the model ID changed to the backend model. `anthropic-version` and `anthropic-beta` headers reach the backend unchanged. Valet relays native SSE events incrementally, including pings, thinking, partial tool JSON, usage and final message events. It aliases the model in both JSON Messages and streamed `message_start.message`. Retry/request-ID headers and native backend errors are preserved. Errors generated by Valet use the Anthropic error envelope on Messages routes, while rejection diagnostics remain redacted.

Clients that accidentally append `/v1` to their Anthropic base can also reach `/v1/v1/messages` and `/v1/v1/messages/count_tokens`; other duplicated paths are not aliases. OpenAI clients keep using the existing `/v1` base URL.

Protocol references: [Claude Code gateway compatibility](https://code.claude.com/docs/en/llm-gateway-protocol), [Anthropic streaming](https://platform.claude.com/docs/en/build-with-claude/streaming), [Infernix native serving](https://github.com/Wallawalla47/Infernix/blob/main/docs/serving.md).

### Vision discovery

- `supports_vision` and `input_modalities` advertise the **configured** profile: `["text", "image"]` when enabled, otherwise `["text"]`. They do not load or probe a model. `loaded` separately verifies the resident launch.
- For an installed Infernix artifact with vision support, append `--vision --vision-offload on` to its existing `args` in local config, preserving its tuning. Offload keeps the tower in system RAM and borrows GPU memory while encoding images. Reopen Valet and load the profile when active work is finished. Valet does not rewrite profiles or assume every artifact supports vision.
- Strata discovery requires `--vision` and its vision executable, projection and model settings. A configured vision section does not prove GPU execution; inspect native encoder logs for CPU fallback.
- Submit images through Chat Completions `image_url` content parts. Model discovery extensions are documented here for agent clients; clients must opt into using them.

### Provider rejection diagnostics

- Before routing, malformed inference requests retain the existing HTTP 400 response. Oversized bodies return HTTP 413; the limit remains 64 MiB. Chunked transfer is unsupported; send one valid `Content-Length`.
- Rejections carry `X-Request-ID`. Match it to a `provider_request_rejected` event under the configured state directory's `issues/` folder. Events contain a fixed reason code, declared/received byte counts, elapsed time, endpoint and optional fixed exception class. Retention follows the existing bounded issue store.
- Reasons distinguish missing/invalid lengths, unsupported transfer encoding, oversize or incomplete bodies, read errors/timeouts, invalid JSON/UTF-8, non-object JSON and invalid model fields. Bodies, images, header values, exception text and credentials are not logged.
- The socket timeout remains **30 seconds without read progress**, not a 30-second total request deadline. Model loading/forwarding waits are separate. Body validation runs before profile selection; a 400 here does not establish a model/router failure.
- Optional native Strata tool-call diagnostics are packaged separately: see [patch instructions](../backends/strata/patches/README.md). Application upgrades do not modify a live external backend.


## Structured outputs and Responses

- `GET /v1/models` and `GET /v1/models/{id}` expose `supports_json_mode`, `supports_json_schema`, `supports_structured_outputs`, `structured_output`, and separate `tool_calling.strict_schema` metadata. Unknown guarantees are `null`.
- `structured_output` names formats, enforcement method, constrained decoding, schema validation, schema scope, stream buffering, and endpoint-specific request fields. Infernix and llama.cpp use backend-supported grammar subsets; Strata/DeepSeek/Maya prompt then validate and buffer structured streams. Schema compliance is distinct from semantic answer accuracy.
- Strata schema support is checked in its serving Python environment, cached for five minutes. Install the validator there: `<strata-python> -m pip install "jsonschema>=4.23,<5"`. Strata accepts object-root schemas and local references; malformed or nonconforming generations fail instead of being reported as successful JSON. If a running frontend already cached the missing dependency, its next safe restart is required; installing the package does not reload an engine.
- Chat Completions forwards `response_format` unchanged. Responses forwards `text.format`, `previous_response_id`, `store`, tools, and streaming options unchanged; only the model alias is translated.
- `POST /v1/responses` generation and SSE are enabled for Infernix, Strata, DeepSeek, Maya, Delta, and llama.cpp. Separate Responses resource-management routes are not proxied. Valet does not claim Infernix Anthropic `output_config.format` support; strict tool schemas are advertised independently.
- Discovery and dependency checks never load a model or modify profile tuning. Unsupported legacy backends continue rejecting Responses generation before admission.


## Native Project Maya DeepSeek

- Register `engine: "maya"` under `profiles`; use the installed `maya-ds4.exe` and the existing GGUF artifact.
- Supply absolute `server_python`, `server_script` (`serve/server.py`), `pack`, and `tokenizer` paths. Install Maya's Python dependencies separately.
- Valet fixes the loopback listener, context, and single serving slot. Pass native performance and vision options through `args`; use `--cpu-threads` for worker count, and `--threads on` for chunked prefill.
- Optional `env` accepts `MAYA_*`, `DS4_*`, Python dependency paths, and CUDA device selection. Configure credentials only through Valet's existing API token; Valet forwards it as `MAYA_API_KEY`.
- Preflight checks model shards and the pack's referenced assets before switching. Ownership verifies the frontend process, command, runtime config hash, and profile settings; stopping an owned frontend also stops its engine descendants.
- Readiness checks Maya service identity, model, context, serving slot, engine-backed slots, health, and unloaded state. Discovery advertises explicitly enabled vision and a context shared by input/output. An omitted output limit uses the remaining context.
- Keep the memory guard enabled. Bound the expert RAM cache and leave headroom for image processing and Windows mapped-file working sets; expert cache size does not change model precision or active experts.


## Native Strata DeepSeek engine

- Register `engine: "dsv41"` for the installed `strata-dsv41.exe`; supply the same absolute pack, tokenizer, Python, and `serve/server.py` fields as the Maya adapter.
- Valet launches Strata's own frontend with `--engine strata` and `arch: "deepseek41"`. The native vision tower needs `--vision on` and its exact model companion in the pack.
- Credentials use the existing Valet token via `STRATA_API_KEY`. Environment overrides accept `STRATA_*`, `DS4_*`, Python dependency paths, and CUDA device selection; API keys cannot be overridden in profile environment fields.
- The same owned-process, asset preflight, fixed context/slot, memory guard, and descendant cleanup rules apply. Discovery advertises the single context pool, shared input/output budget, and configured 32K output default.
- Check quantization compatibility before switching: released DeepSeek engine 0.1.59 does not read Q5_K Engram tables. Existing Unsloth sets using those tables require the upstream Q5_K reader fix; dense Q5_K support alone does not establish Engram support.


## Native Delta DeepSeek adapter

- Register `engine: "delta"` for a separately installed `ds41_generate.exe`; provide absolute `server_python`, `server_script` (`serve_ds41.py`), and tokenizer paths in the local profile.
- Valet fixes the loopback listener, single slot, model artifact and context; extra arguments cannot override them. Credentials use Valet's existing token through `STRATA_API_KEY`.
- The adapter verifies split GGUF shards and optional draft assets before switching, then verifies the frontend command, runtime config hash, model/context readiness and owned engine descendants.
- Delta is an optional experimental backend. This adapter does not imply vision, schema enforcement, or performance parity with other engines. Keep engines and model presets outside the repository.


### Python frontend ownership on Windows

For the native Python-fronted adapters, `server_python` must name the actual interpreter executable that owns the listener, not a Windows virtual-environment redirector. Obtain it from the serving environment with `python -c "import sys; print(sys._base_executable)"`; expose that environment's dependencies through its `Lib/site-packages` entry in the profile's `PYTHONPATH`. The adapter deliberately refuses to treat an unrelated child listener as owned. Valet's own environment and the existing managed Strata profiles do not need this override.
