"""OpenAI and Anthropic discovery/inference for Valet's configured profiles."""
import hmac
import ipaddress
import http.client
import json
import time
import uuid
from ai_issues import record_issue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from ai_basalt import DEFAULT_OUTPUT_TOKENS
from ai_provider_runtime import ProfileRouter, ProfileUnavailable
from ai_capabilities import RESPONSES_BACKENDS
from ai_http_diagnostics import error_reason, ResponseShape

PORT = 8079
BACKEND_PORT = 8080
CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"
MESSAGES = "/v1/messages"
COUNT_TOKENS = MESSAGES + "/count_tokens"
MAX_BODY = 64 * 1024 * 1024


def endpoint(url):
    path = urlsplit(url).path.rstrip("/")
    # Accept the common OpenAI-style base URL mistake for Anthropic clients.
    return {"/v1" + MESSAGES: MESSAGES,
            "/v1" + COUNT_TOKENS: COUNT_TOKENS}.get(path, path)


def model_info(key, profile, loaded=False):
    context = profile["context"]
    result = dict(id=key, object="model", created=0, owned_by="inference-valet",
                  name=profile["label"], display_name=profile["label"], context_length=context,
                  backend=profile["engine"], backend_model=profile["model"],
                  parallel_slots=profile["slots"], loaded=bool(loaded))
    for field in ("kv_cache_tokens", "kv_shared", "kv_cache_tokens_per_slot",
                  "default_max_output_tokens", "max_output_tokens",
                  "output_tokens_share_context", "context_reserved_tokens",
                  "recommended_max_input_tokens", "recommended_max_output_tokens", "supports_tool_calling",
                  "supports_vision", "input_modalities", "supports_json_mode",
                  "supports_json_schema", "supports_structured_outputs", "structured_output", "tool_calling"):
        if field in profile:
            result[field] = profile[field]
    return result


def alias_response(payload, profile_id):
    if isinstance(payload, dict):
        if "model" in payload:
            payload["model"] = profile_id
        for field in ("response", "message"):
            nested = payload.get(field)
            if isinstance(nested, dict) and "model" in nested:
                nested["model"] = profile_id
    return payload


def make_server(key, profiles, active_profile, port=PORT, backend_port=BACKEND_PORT, lan=None, lan_clients=None, router=None, loaded_profile=None, diagnostics=record_issue, performance=None, telemetry=None):
    """Bind loopback or a specific LAN address and restrict LAN peers to its subnet."""
    if not key:
        raise ValueError("Set the Valet API token before starting the provider endpoint.")
    interface = ipaddress.IPv4Interface(lan) if lan else None
    if interface and (interface.ip.is_loopback or interface.ip.is_unspecified or
                      interface.ip.is_multicast or interface.network.prefixlen < 8):
        raise ValueError("Set provider_lan to a specific IPv4 address and LAN subnet.")
    allowed = ()
    if interface:
        if lan_clients is not None and (not isinstance(lan_clients, list) or not lan_clients):
            raise ValueError("Set provider_lan_clients to a list of allowed IPv4 subnets.")
        allowed = tuple(ipaddress.IPv4Network(value) for value in lan_clients) if lan_clients else (interface.network,)
    router = router or ProfileRouter(active_profile)
    resident_profile = loaded_profile or active_profile
    if performance is None:
        from ai_llamacpp_metrics import observe_owned
        performance = observe_owned
    bearer = "Bearer " + key
    authorization = bearer.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(30)
            self.request_id = uuid.uuid4().hex

        def anthropic(self):
            return endpoint(self.path) in (MESSAGES, COUNT_TOKENS) or bool(self.headers.get("anthropic-version"))

        def send_json(self, status, payload, no_store=False):
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if no_store:
                self.send_header('Cache-Control', 'no-store')
            if request_id := getattr(self, "request_id", None):
                self.send_header("X-Request-ID", request_id)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def error(self, status, message, code, param=None):
            if status >= 500:
                self.note_failure(status, 'valet', code)
            if self.anthropic():
                kind = {401: "authentication_error", 403: "permission_error",
                        404: "not_found_error", 413: "request_too_large",
                        502: "api_error", 503: "api_error"}.get(status, "invalid_request_error")
                self.send_json(status, dict(type="error", error=dict(type=kind, message=message),
                                            request_id=self.request_id))
                return
            kind = {401: "authentication_error", 502: "server_error", 503: "server_error"}.get(
                status, "invalid_request_error")
            self.send_json(status, {"error": dict(message=message, type=kind, code=code, param=param)})

        def note_failure(self, status, origin, reason):
            self.note_diagnostic('provider_service_failure', 'Inference service could not answer a request.',status,origin,reason)

        def note_diagnostic(self, event_code, message, status, origin, reason, **extra):
            # All strings below are generated here or selected from configured profiles.
            # Never include exception text, backend messages, bodies or header values.
            try:
                diagnostics(event_code, message,
                    request_id=self.request_id, endpoint=endpoint(self.path), status=status,
                    origin=origin, reason=reason,
                    profile_id=getattr(self, 'profile_key', None),
                    backend=getattr(self, 'backend_kind', None),
                    elapsed_seconds=round(time.monotonic()-getattr(self, 'body_started', time.monotonic()), 3),
                    route_wait_seconds=getattr(self, 'route_wait', None),
                    body_bytes_declared=getattr(self, 'body_declared', None),
                    body_bytes_received=getattr(self, 'body_received', None),
                    provider=router.snapshot(), **extra)
            except Exception:
                pass  # Logging must never affect the response or release of admission.

        def authorized(self):
            if interface and not any(ipaddress.IPv4Address(self.client_address[0]) in subnet for subnet in allowed):
                self.error(403, "This provider is restricted to the configured LAN subnets.", "access_denied")
                return False
            value = self.headers.get("Authorization", "").encode("utf-8")
            api_key = self.headers.get("x-api-key", "").encode("utf-8")
            if hmac.compare_digest(value, authorization) or hmac.compare_digest(api_key, key.encode("utf-8")):
                return True
            self.error(401, "A valid Valet API token is required.", "invalid_api_key")
            return False

        def do_GET(self):
            if not self.authorized():
                return
            path = endpoint(self.path)
            if path in ('/metrics', '/v1/metrics'):
                if telemetry is None:
                    self.error(503, 'Metrics sampling is unavailable.', 'metrics_unavailable')
                    return
                snapshot = telemetry.snapshot()
                snapshot['provider'] = router.snapshot()
                if path == '/v1/metrics':
                    self.send_json(200, snapshot, no_store=True)
                else:
                    from ai_metrics import prometheus
                    data = prometheus(snapshot).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/plain; version=0.0.4; charset=utf-8')
                    self.send_header('Content-Length', str(len(data)))
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    self.wfile.write(data)
                return
            catalog = profiles()
            if path == "/v1/models":
                loaded = resident_profile(catalog)
                self.send_json(200, dict(object="list", data=[
                    model_info(k, p, loaded=k == loaded) for k, p in catalog.items()],
                    has_more=False, first_id=next(iter(catalog), None),
                    last_id=next(reversed(catalog), None)))
                return
            if path.startswith("/v1/models/"):
                key = unquote(path.removeprefix("/v1/models/"))
                if key in catalog:
                    self.send_json(200, model_info(key, catalog[key], loaded=key == resident_profile(catalog)))
                    return
                self.error(404, "Unknown Valet profile.", "model_not_found", "model")
                return
            self.error(404, "Unknown provider endpoint.", "not_found")

        def reject_body(self, reason, status=400, exception_type=None):
            # Counts and fixed reason codes only: never log bodies, header values or exception text.
            details = dict(request_id=self.request_id, endpoint=urlsplit(self.path).path,
                           reason=reason, status=status, body_bytes_declared=self.body_declared,
                           body_bytes_received=self.body_received,
                           elapsed_seconds=round(time.monotonic() - self.body_started, 3))
            if exception_type:
                details["exception_type"] = exception_type
            try:
                diagnostics("provider_request_rejected", "Valet rejected an inference request before routing.", **details)
            except Exception:
                pass  # Diagnostics must not prevent the HTTP response.
            if status == 413:
                self.error(413, "Request body is too large.", "request_too_large")
            else:
                self.error(400, "Send a JSON object with a model profile ID.", "invalid_request", "model")

        def do_POST(self):
            if not self.authorized():
                return
            path = endpoint(self.path)
            if path not in (CHAT, RESPONSES, MESSAGES, COUNT_TOKENS):
                self.error(404, "Unknown provider endpoint.", "not_found")
                return
            self.body_declared = None
            self.body_received = 0
            self.body_started = time.monotonic()
            if self.headers.get("Transfer-Encoding"):
                self.reject_body("unsupported_transfer_encoding")
                return
            lengths = self.headers.get_all("Content-Length", [])
            if not lengths:
                self.reject_body("missing_content_length")
                return
            try:
                if len(lengths) != 1:
                    raise ValueError
                size = int(lengths[0])
                if size < 1:
                    raise ValueError
                self.body_declared = size
            except ValueError:
                self.reject_body("invalid_content_length")
                return
            if size > MAX_BODY:
                self.reject_body("body_too_large", status=413)
                return
            body = bytearray()
            try:
                while self.body_received < size:
                    chunk = self.rfile.read1(min(65536, size - self.body_received))
                    if not chunk:
                        self.reject_body("incomplete_body")
                        return
                    body.extend(chunk)
                    self.body_received += len(chunk)
            except TimeoutError:
                self.reject_body("body_read_timeout", exception_type="TimeoutError")
                return
            except OSError:
                self.reject_body("body_read_error", exception_type="OSError")
                return
            try:
                payload = json.loads(body)
            except UnicodeDecodeError:
                self.reject_body("invalid_utf8")
                return
            except ValueError:
                self.reject_body("invalid_json")
                return
            if not isinstance(payload, dict):
                self.reject_body("not_json_object")
                return
            key = payload.get("model")
            if not isinstance(key, str) or not key:
                self.reject_body("invalid_model_field")
                return
            catalog = profiles()
            active = active_profile(catalog)
            profile_key = key
            if key not in catalog:
                matches = [k for k, p in catalog.items() if p["model"] == key]
                if active in matches:
                    profile_key = active
                elif len(matches) == 1:
                    profile_key = matches[0]
                elif matches:
                    self.error(400, "This backend model has multiple profiles. Use a Valet profile ID.", "ambiguous_model", "model")
                    return
            profile = catalog.get(profile_key)
            if profile is None:
                self.error(404, "Unknown Valet profile.", "model_not_found", "model")
                return
            if path == RESPONSES and profile["engine"] not in RESPONSES_BACKENDS:
                self.error(404, "Use Chat Completions with this backend.", "unsupported_endpoint")
                return
            try:
                self.profile_key, self.backend_kind = profile_key, profile['engine']
                admitted = time.monotonic()
                with router.use(profile_key, catalog):
                    self.route_wait = round(time.monotonic()-admitted, 3)
                    payload["model"] = profile["model"]
                    if profile['engine'] == 'basalt':
                        output_default = profile.get('default_max_output_tokens', DEFAULT_OUTPUT_TOKENS)
                        if path == CHAT and not {'max_completion_tokens', 'max_tokens'} & payload.keys():
                            payload['max_completion_tokens'] = output_default
                        elif path == RESPONSES:
                            payload.setdefault('max_output_tokens', output_default)
                    observer = None
                    if profile['engine'] == 'llamacpp' and path != COUNT_TOKENS:
                        try:
                            observer = performance(admitted)
                        except Exception:
                            pass  # Telemetry never changes request routing or availability.
                    self.forward(path, payload, key, observer)
            except ProfileUnavailable as exc:
                self.error(503, str(exc), exc.code, "model")

        def forward(self, path, payload, key, observer=None):
            conn = http.client.HTTPConnection("127.0.0.1", backend_port, timeout=620)
            started = False
            status, failed = 502, False
            shape = ResponseShape(path)
            streaming = False
            phase, failure_phase = 'upstream_request', None
            def observe(method, *args):
                if observer is not None:
                    try:
                        getattr(observer, method)(*args)
                    except Exception:
                        pass
            try:
                headers = {"Content-Type": "application/json", "Authorization": bearer,
                           "X-Valet-Request-ID": self.request_id}
                # Native backends implement Messages, including tools, images and thinking.
                # Keep protocol hints intact; never forward client credentials or hop headers.
                for name in ("anthropic-version", "anthropic-beta"):
                    if values := self.headers.get_all(name):
                        headers[name] = ",".join(values)
                conn.request("POST", path, body=json.dumps(payload).encode("utf-8"), headers=headers)
                phase = 'upstream_headers'
                response = conn.getresponse()
                status = response.status
                content_type = response.getheader("Content-Type", "application/json")
                if content_type.startswith("text/event-stream"):
                    streaming = True
                    if status >= 500:
                        self.note_failure(status, 'backend', 'backend_http_'+str(status))
                    started = True
                    self.send_response(response.status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Cache-Control", "no-cache")
                    self.response_headers(response)
                    self.end_headers()
                    phase = 'upstream_read'
                    for line in response:
                        shape.wire_bytes += len(line)
                        if line.startswith(b'data:') and line[5:].strip()==b'[DONE]':shape.terminal=True
                        if line.startswith(b"data:") and line.strip() != b"data: [DONE]":
                            try:
                                event = json.loads(line[5:])
                                try:shape.event(event)
                                except Exception:pass
                                observe('event', event)
                                event = alias_response(event, key)
                                line = b"data: " + json.dumps(event).encode("utf-8") + b"\n"
                            except ValueError:
                                shape.parse_errors += 1
                        phase = 'downstream_write'
                        self.wfile.write(line)
                        self.wfile.flush()
                        phase = 'upstream_read'
                    return
                phase = 'upstream_read'
                data = response.read()
                shape.wire_bytes = len(data)
                if status >= 500:
                    try:
                        failure = json.loads(data) if len(data) <= 65536 else None
                    except (ValueError, UnicodeError):
                        failure = None
                    self.note_failure(status, 'backend', error_reason(failure))
                if content_type.startswith("application/json") and response.status < 400:
                    event = json.loads(data)
                    try:shape.event(event,False)
                    except Exception:pass
                    observe('event', event, False)
                    data = json.dumps(alias_response(event, key)).encode("utf-8")
                phase = 'downstream_write'
                started = True
                self.send_response(response.status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.response_headers(response)
                self.end_headers()
                self.wfile.write(data)
            except (OSError, http.client.HTTPException, ValueError):
                failed = True
                failure_phase = phase
                if not started:
                    self.error(502, "The Valet backend could not answer the request.", "backend_unavailable")
            finally:
                conn.close()
                if 200 <= status < 300 and path != COUNT_TOKENS and (started or not failed):
                    try:
                        reason = shape.anomaly(streaming,failure_phase)
                        if reason:self.note_diagnostic('provider_response_anomaly','Inference response had an unusual output shape.',
                            status,'proxy' if failure_phase=='downstream_write' else 'backend',reason,
                            response_shape=shape.summary(),response_streamed=streaming,headers_sent=started,failure_phase=failure_phase)
                    except Exception:pass
                observe('finish', status, failed)

        def response_headers(self, response):
            self.send_header("X-Request-ID", self.request_id)
            for name, value in response.getheaders():
                if name.lower() in ("request-id", "retry-after", "retry-after-ms", "x-should-retry") or name.lower().startswith("anthropic-ratelimit-"):
                    self.send_header(name, value)

    return ThreadingHTTPServer((str(interface.ip) if interface else "127.0.0.1", port), Handler)
