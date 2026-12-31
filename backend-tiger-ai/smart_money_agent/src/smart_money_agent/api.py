import hmac
import json
import logging
import re
from time import monotonic
from contextlib import asynccontextmanager
from ipaddress import ip_address
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers

from smart_money_agent.i18n import DISCLAIMER_EN, localized
from smart_money_agent.locales import active_locale, request_locale
from pydantic import ValidationError
from smart_money_agent.models import ChatRequest, strict_json
from smart_money_agent.settings import Settings
from smart_money_agent.eval_config import evidence
from smart_money_agent.storage import Database, RateLimiter
from smart_money_agent.service import ChatService
from smart_money_agent.errors import AgentError, Forbidden
from smart_money_agent.responses import error_response
from smart_money_agent.security.input_guard import InputGuard
from smart_money_agent.agent import SingleAgent
from smart_money_agent.observability import Audit, current_trace_id, observe
from smart_money_agent.llm.providers import MockModel, LiveModel

logger = logging.getLogger(__name__)


class ChatTelemetryMiddleware:
    """Time the ASGI request through the final response send, including body limits."""

    def __init__(self, app, audit, demo_mode=False, input_guard_enabled=True, unknown_fallback_enabled=True):
        self.app, self.audit = app, audit
        self.demo_mode, self.input_guard_enabled = demo_mode, input_guard_enabled
        self.unknown_fallback_enabled = unknown_fallback_enabled

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/v1/chat" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        started = monotonic()
        state = scope.setdefault("state", {})
        status = 500
        with self.audit.request() as span:

            async def traced_send(message):
                nonlocal status
                if message["type"] == "http.response.start":
                    status = message["status"]
                    if current_trace_id():
                        message = {
                            **message,
                            "headers": [
                                *message.get("headers", []),
                                (b"x-trace-id", current_trace_id().encode("ascii")),
                            ],
                        }
                    message = {
                        **message,
                        "headers": [
                            *message.get("headers", []),
                            (b"x-demo-mode", str(self.demo_mode).lower().encode("ascii")),
                            (b"x-input-guard", b"enabled" if self.input_guard_enabled else b"disabled"),
                            (
                                b"x-unknown-fallback",
                                b"enabled" if self.unknown_fallback_enabled else b"disabled",
                            ),
                        ],
                    }
                await send(message)

            try:
                await self.app(scope, receive, traced_send)
            except BaseException:
                state["telemetry_result"] = {"status": "error", "code": "RESPONSE_ABORTED"}
                raise
            finally:
                result = state.get("telemetry_result") or {
                    "status": "error",
                    "code": "PAYLOAD_TOO_LARGE" if status == 413 else "INTERNAL_ERROR",
                }
                self.audit.finish_request(
                    span,
                    {
                        **result,
                        "demo_mode": self.demo_mode,
                        "input_guard_enabled": self.input_guard_enabled,
                        "unknown_fallback_enabled": self.unknown_fallback_enabled,
                    },
                    status,
                    monotonic() - started,
                )


class BodyLimitMiddleware:
    def __init__(self, app, limit=32768, error_meta=None, default_locale="en"):
        self.default_locale = default_locale
        self.app, self.limit = app, limit
        self.error_meta = error_meta or {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        locale = request_locale(Headers(raw=scope.get("headers", [])).get("accept-language"), self.default_locale)
        token = active_locale.set(locale)
        try:
            await self._read(scope, receive, send, locale)
        finally:
            active_locale.reset(token)

    async def _read(self, scope, receive, send, locale):
        chunks = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.limit:
                error = AgentError("PAYLOAD_TOO_LARGE", "请求正文超出上限。", 413)
                body = error_response(error)
                body["meta"].update(self.error_meta)
                body["meta"]["trace_id"] = current_trace_id()
                return await JSONResponse(
                    localized(body, locale), status_code=413, headers={"Content-Language": locale}
                )(scope, receive, send)
            chunks.append(chunk)
            if not message.get("more_body"):
                break

        async def cached_receive():
            return {"type": "http.request", "body": b"".join(chunks), "more_body": False}

        await self.app(scope, cached_receive, send)


def create_app(settings=None, model=None):
    settings = settings or Settings()
    # Freeze the validated policy for this app instance. Requests cannot toggle it.
    settings.validate_deployment()
    demo_mode, input_guard_enabled = settings.demo_mode, settings.input_guard_enabled
    db = Database(settings)
    audit = Audit(db, settings)
    model = model or (MockModel() if settings.model_mode == "mock" else LiveModel(settings))
    logger.info(
        "app_configured model_mode=%s adapter=%s rag_mode=%s snapshot_freshness_check_enabled=%s",
        settings.model_mode,
        type(model).__name__,
        settings.rag_mode,
        settings.snapshot_freshness_check_enabled,
    )
    (logger.info if input_guard_enabled else logger.warning)(
        "input_guard_configured demo_mode=%s input_guard_enabled=%s", demo_mode, input_guard_enabled
    )

    @asynccontextmanager
    async def lifespan(app):
        try:
            await db.open()
            # Migrations/setup are an operator action; runtime never grants itself DDL.
            app.state.service = ChatService(db, settings, model, SingleAgent(), audit)
            await audit.start()
            yield
        finally:
            await audit.close()
            await model.close()
            await db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BodyLimitMiddleware, default_locale=settings.question_locale)
    app.add_middleware(
        ChatTelemetryMiddleware,
        audit=audit,
        demo_mode=demo_mode,
        input_guard_enabled=input_guard_enabled,
        unknown_fallback_enabled=settings.unknown_fallback_enabled,
    )
    app.state.db = db
    app.state.settings = settings
    app.state.model = model
    app.state.audit = audit
    limiter = RateLimiter(db)
    guard = InputGuard()

    def authenticate(key):
        for configured, principal in settings.api_keys.items():
            if key and hmac.compare_digest(key, configured):
                return principal
        raise AgentError("UNAUTHORIZED", "缺少或无效的API凭据。", 401)

    @app.post("/v1/chat")
    async def chat(http: Request):
        response = await _chat(http)
        body = json.loads(response.body)
        # Replays return the original stored language, even after a configuration change.
        response.headers["Content-Language"] = "en" if body.get("disclaimer") == DISCLAIMER_EN else "zh"
        http.state.telemetry_result = {
            **({"response_content": body} if settings.langfuse_capture_content else {}),
            **{
                key: body.get(key)
                for key in ("request_id", "session_id", "code", "status", "intent", "scenario")
            },
            "meta": {
                "returned_count": (body.get("meta") or {}).get("returned_count", 0),
                "data_source": (body.get("meta") or {}).get("data_source"),
                "rag_mode": (body.get("meta") or {}).get("rag_mode"),
                "source_request_id": (body.get("meta") or {}).get("source_request_id"),
                "rag_diagnostics": (body.get("meta") or {}).get("rag_diagnostics"),
                "batch_id": (body.get("meta") or {}).get("batch_id"),
                "window_days": (body.get("meta") or {}).get("window_days"),
            },
        }
        return response

    async def _chat(http: Request):
        request = None
        try:
            with observe("auth.validate"):
                principal = authenticate(http.headers.get("x-api-key"))
            with observe("input.validate"):
                raw = strict_json((await http.body()).decode("utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("object required")
                p = raw.get("parameters") or {}
                address = p.get("wallet_address", "") if isinstance(p, dict) else ""
                if raw.get("chain", "solana") != "solana" or (
                    isinstance(address, str) and re.fullmatch(r"0x[0-9a-fA-F]{40}", address)
                ):
                    raise AgentError("UNSUPPORTED_CHAIN", "当前仅支持Solana地址。", 400)
                # 阶段4/6：schema → 输入守卫 → 限流 → 业务服务；任何阶段都不打印原始请求。
                request = ChatRequest.model_validate(raw)
            with audit.bind_request(request, principal):
                with observe(
                    "input.guard",
                    metadata={"demo_mode": demo_mode, "input_guard_enabled": input_guard_enabled},
                ) as span:
                    if input_guard_enabled:
                        guard.enforce(request.message)
                        span.update(output={"decision": "allowed"})
                    else:
                        span.update(
                            level="WARNING",
                            status_message="INPUT_GUARD_DISABLED_FOR_DEMO",
                            output={"decision": "skipped", "reason": "DEMO_MODE"},
                        )
                        audit.emit(
                            "input_guard_skipped",
                            request_id=str(request.request_id),
                            demo_mode=demo_mode,
                            input_guard_enabled=False,
                            reason="DEMO_MODE",
                        )
                with observe("request.rate_limit"):
                    await limiter.check(principal, http.client.host if http.client else "unknown")
                response, status = await app.state.service.handle(request, principal)
                headers = {}
                if response.get("error", {}):
                    retry = response["error"].get("retry_after_seconds")
                    if retry is not None:
                        headers["Retry-After"] = str(retry)
                return JSONResponse(response, status_code=status, headers=headers)
        except (ValidationError, ValueError, UnicodeError, json.JSONDecodeError):
            error = AgentError("INVALID_ARGUMENT", "请求字段、地址或参数不合法。", 400)
        except AgentError as exc:
            error = exc
        except Exception as exc:
            audit.emit("request_failed", error_type=type(exc).__name__)
            error = AgentError("DB_UNAVAILABLE", "服务暂时不可用。", 503, True)
        audit.emit(
            "input_rejected" if isinstance(error, Forbidden) else "request_rejected",
            request_id=str(request.request_id) if request else None,
            code=error.code,
            reason=getattr(error, "reason", error.code),
        )
        body = error_response(error, request)
        body["meta"]["trace_id"] = current_trace_id()
        return JSONResponse(
            localized(body, active_locale.get() or settings.question_locale),
            status_code=error.http_status,
            headers={"Retry-After": str(error.retry_after)} if error.retry_after else None,
        )

    @app.get("/health/ready")
    async def ready(http: Request):
        locale = request_locale(http.headers.get("accept-language"), settings.question_locale)
        if not hmac.compare_digest(
            http.headers.get("x-service-key", ""), settings.ready_key.get_secret_value()
        ):
            return JSONResponse(
                localized(error_response(AgentError("UNAUTHORIZED", "需要内部探针凭据。", 401)), locale), status_code=401
            )
        try:
            if not ip_address(http.client.host).is_loopback:
                raise ValueError("internal probe only")
        except ValueError:
            return JSONResponse(localized(error_response(Forbidden()), locale), status_code=403)
        checks = {"database": "error", "session_store": "error", "snapshot": "error", "configuration": "ok"}
        probe_snapshot = None
        try:
            async with db.reader.connection() as conn:
                await conn.execute("SELECT 1")
                checks["database"] = "ok"
            async with db.session.connection() as conn:
                await conn.execute("SELECT session_id FROM smart_money.chat_sessions LIMIT 1")
                await conn.execute("SELECT request_id FROM smart_money.conversation_logs LIMIT 1")
                checks["session_store"] = "ok"
            probe_snapshot = await app.state.service.repository.snapshot()
            checks["snapshot"] = "ok"
        except Exception:
            pass
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse(
            {
                "status": "ok" if ok else "error",
                "code": "READY" if ok else "NOT_READY",
                "checks": checks,
                "evaluation_config": evidence(settings),
                "batch_id": str(probe_snapshot["batch_id"]) if probe_snapshot else None,
                "disclaimer": DISCLAIMER_EN if locale == "en" else "内容不构成任何投资建议。",
            },
            status_code=200 if ok else 503,
        )

    return app
