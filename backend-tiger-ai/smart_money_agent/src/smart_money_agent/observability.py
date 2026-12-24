"""Bounded, best-effort telemetry with redacted, idempotent replay after an outage."""

import asyncio
import fcntl
import json
import logging
import os
import re
import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4
from psycopg.types.json import Jsonb
from smart_money_agent.langfuse_v4 import apply_current, current_attributes

logger = logging.getLogger("smart_money.audit")
SAFE_FIELDS = {
    "request_id",
    "batch_id",
    "scenario",
    "code",
    "error_type",
    "reason",
    "purpose",
    "model",
    "attempt",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "policy_version",
    "source",
    "stage",
    "error_category",
    "retryable",
    "repair_attempt",
    "demo_mode",
    "input_guard_enabled",
    "unknown_fallback_enabled",
}
MAX_SPOOL_FILE = 256 * 1024
MAX_SPOOL_TOTAL = 1024 * 1024
MAX_EVENT_BYTES = 4096
_AUDIT = ContextVar("smart_money_audit", default=None)
_TRACE = ContextVar("smart_money_trace", default=None)
_METRICS = ContextVar("smart_money_metrics", default=None)
_CAPTURE = ContextVar("smart_money_telemetry_capture", default=None)
_COMPARISON = ContextVar("smart_money_comparison", default={})


@contextmanager
def capture_telemetry(**comparison):
    """Request-local collector for ASGI callers, independent of Langfuse availability."""
    records = []
    token = _CAPTURE.set(records)
    context = _COMPARISON.set(comparison)
    try:
        yield records
    finally:
        _COMPARISON.reset(context)
        _CAPTURE.reset(token)


def capture_content():
    audit = _AUDIT.get()
    return audit is not None and audit.settings.langfuse_capture_content


def telemetry_content(value):
    """Bounded content export; never include credential fields in a wire payload."""
    def clean(item):
        if isinstance(item, dict):
            return {key: ("[REDACTED]" if str(key).lower() in {
                "authorization", "api_key", "secret_key", "password", "reader_dsn", "session_dsn"
            } else clean(v)) for key, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [clean(v) for v in item]
        return item
    result = clean(value)
    audit = _AUDIT.get()
    limit = audit.settings.langfuse_content_max_chars if audit is not None else 200000
    encoded = json.dumps(result, ensure_ascii=False, default=str)
    return result if len(encoded) <= limit else {"content_truncated": True, "original_chars": len(encoded),
                                                "preview": encoded[:limit]}


@contextmanager
def attributes(**kwargs):
    """Propagation is best effort too; SDK absence/failure must not reject a request."""
    audit = _AUDIT.get()
    manager = None
    if audit is not None and audit.lf is not None:
        try:
            from langfuse import propagate_attributes

            candidate = propagate_attributes(**kwargs)
            candidate.__enter__()
            manager = candidate
        except Exception as exc:
            logger.warning("langfuse_attributes_failed error_type=%s", type(exc).__name__)
    try:
        yield
    finally:
        if manager is not None:
            try:
                manager.__exit__(None, None, None)
            except Exception as exc:
                logger.warning("langfuse_attributes_end_failed error_type=%s", type(exc).__name__)


def error_details(exc):
    code = getattr(exc, "code", type(exc).__name__)
    if type(exc).__name__ in {"ValidationError", "PlanRejected"}:
        category = "schema" if type(exc).__name__ == "ValidationError" else "logic"
    elif isinstance(exc, json.JSONDecodeError):
        category = "json"
    elif type(exc).__module__.startswith(("psycopg", "psycopg_pool")):
        category = "database"
    elif code in {"DATA_STALE", "DATA_NOT_READY", "VECTOR_NOT_FOUND"}:
        category = "data"
    elif code in {"MODEL_TIMEOUT", "REQUEST_TIMEOUT"} or isinstance(exc, TimeoutError):
        category = "timeout"
    elif code in {"LLM_INVALID_JSON", "ROUTE_FAILED"}:
        category = "model_output"
    elif code == "FORBIDDEN":
        category = "authorization"
    elif code == "DB_UNAVAILABLE":
        category = "database"
    else:
        category = "code" if not hasattr(exc, "code") else "business"
    details = {
        "code": code,
        "error_type": type(exc).__name__,
        "error_category": category,
        "retryable": bool(getattr(exc, "retryable", False)),
    }
    trace = exc.__traceback__
    while trace is not None:
        module = trace.tb_frame.f_globals.get("__name__", "")
        if module.startswith("smart_money_agent"):
            details.update(
                {
                    "error_module": module,
                    "error_function": trace.tb_frame.f_code.co_name,
                    "error_line": trace.tb_lineno,
                }
            )
        trace = trace.tb_next
    return details


@dataclass
class RequestMetrics:
    attempts: int = 0
    usage_reports: int = 0
    tokens: dict = field(default_factory=lambda: {"input": 0, "output": 0, "total": 0})
    reports: dict = field(default_factory=lambda: {"input": 0, "output": 0, "total": 0})
    steps: list = field(default_factory=list)
    request_metadata: dict = field(default_factory=dict)
    input_content: dict | None = None

    def snapshot(self):
        return {
            "model_attempts": self.attempts,
            "usage_reports": self.usage_reports,
            "usage_complete": self.attempts > 0 and all(n == self.attempts for n in self.reports.values()),
            "tokens": {key: self.tokens[key] if self.reports[key] else None for key in self.tokens},
            "steps": list(self.steps),
        }


def model_attempt():
    metrics = _METRICS.get()
    if metrics is not None:
        metrics.attempts += 1


def model_usage(usage):
    metrics = _METRICS.get()
    if metrics is not None and usage:
        metrics.usage_reports += 1
        for key in metrics.tokens:
            if key in usage:
                metrics.tokens[key] += usage[key]
                metrics.reports[key] += 1


def traced(name, *, as_type="span"):
    """Instrument the executing LangChain Runnable closure, retaining async context."""

    def decorate(function):
        @wraps(function)
        async def run(*args, **kwargs):
            with observe(name, as_type=as_type):
                return await function(*args, **kwargs)

        return run

    return decorate


def current_trace_id():
    context = _TRACE.get()
    return context["trace_id"] if context else None


class Observation:
    """Explicit instrumentation; content is exported only under the configured policy."""

    def __init__(self, span=None):
        self.span = span
        self.details = {}

    def update(self, **kwargs):
        for key in ("level", "status_message"):
            if key in kwargs:
                self.details[key] = kwargs[key]
        self.details.update({key: value for key, value in (kwargs.get("metadata") or {}).items()
                             if key in {"purpose", "attempt", "http_status", "protocol"}})
        if self.span is not None:
            try:
                self.span.update(**kwargs)
            except Exception as exc:
                logger.warning("langfuse_update_failed error_type=%s", type(exc).__name__)


@contextmanager
def observe(name, *, as_type="span", **kwargs):
    audit, context = _AUDIT.get(), _TRACE.get()
    span = None
    token = None
    manager = None
    started = monotonic()
    error = None
    if audit is not None and audit.lf is not None:
        try:
            manager = audit.lf.start_as_current_observation(
                name=name, as_type=as_type, trace_context=context, **kwargs
            )
            span = manager.__enter__()
            apply_current(root=name == "smart_money.request")
            token = _TRACE.set({"trace_id": span.trace_id, "parent_span_id": span.id})
        except Exception as exc:
            logger.warning("langfuse_span_failed error_type=%s", type(exc).__name__)
    observation = Observation(span)
    observation.update(metadata=kwargs.get("metadata") or {})
    try:
        yield observation
    except BaseException as exc:
        details = error_details(exc)
        error = details
        observation.update(level="ERROR", status_message=details["code"], metadata=details)
        raise
    finally:
        metrics = _METRICS.get()
        if metrics is not None and name != "smart_money.request":
            metrics.steps.append({"name": name, "type": as_type,
                                  "duration_ms": round((monotonic() - started) * 1000, 3),
                                  "error": error or ({"code": observation.details.get("status_message", "MODEL_HTTP_ERROR")}
                                                     if observation.details.get("level") == "ERROR" else None),
                                  **observation.details})
        if token is not None:
            _TRACE.reset(token)
        if span is not None:
            try:
                # Do not give the SDK the exception object: it can contain credentials,
                # prompts or database text. Errors are represented only by safe fields.
                manager.__exit__(None, None, None)
            except Exception as exc:
                logger.warning("langfuse_end_failed error_type=%s", type(exc).__name__)


class Audit:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings
        self.queue = asyncio.Queue(maxsize=128)
        self.worker = None
        self.experiment_queue = asyncio.Queue(maxsize=32)
        self.experiment_worker = None
        self.lf = None
        self.spool = Path(settings.log_dir) / "audit-spool.jsonl"

    async def start(self):
        self.spool.parent.mkdir(parents=True, exist_ok=True)
        if self.settings.langfuse_enabled:
            try:
                from langfuse import Langfuse

                self.lf = Langfuse(
                    public_key=self.settings.langfuse_public_key,
                    secret_key=self.settings.langfuse_secret_key.get_secret_value(),
                    base_url=self.settings.langfuse_host,
                    environment=self.settings.environment,
                    timeout=2,
                )
                logger.info("langfuse_enabled environment=%s", self.settings.environment)
            except Exception as exc:
                logger.warning("langfuse_initialization_failed error_type=%s", type(exc).__name__)
        # Replay is bounded and retains its file until delivery succeeds. A DB unique
        # event_id makes replay safe even after a crash between INSERT and unlink.
        await self._replay()
        self.worker = asyncio.create_task(self._consume())
        if self.lf is not None and self.settings.langfuse_experiments_enabled:
            self.experiment_worker = asyncio.create_task(self._consume_experiments())

    @contextmanager
    def request(self):
        audit_token = _AUDIT.set(self)
        trace_token = _TRACE.set({"trace_id": uuid4().hex} if self.lf is not None else None)
        metrics_token = _METRICS.set(RequestMetrics())
        try:
            with attributes(trace_name="smart_money.request", metadata={"application": "smart_money",
                            "rag_mode": self.settings.rag_mode, **_COMPARISON.get()}):
                with observe("smart_money.request") as span:
                    yield span
        finally:
            _TRACE.reset(trace_token)
            _AUDIT.reset(audit_token)
            _METRICS.reset(metrics_token)

    @contextmanager
    def bind_request(self, request, principal):
        """Associate manual mode comparisons by identical input and configured group."""
        fingerprint = hashlib.sha256(json.dumps({"message": request.message, "chain": request.chain,
            "parameters": request.parameters.model_dump(exclude_none=True)},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        metadata = {"request_id": str(request.request_id), "input_fingerprint": fingerprint,
                    "comparison_group": self.settings.langfuse_comparison_group, **_COMPARISON.get(),
                    "snapshot_freshness_check_enabled": self.settings.snapshot_freshness_check_enabled}
        metrics = _METRICS.get()
        if metrics is not None:
            metrics.request_metadata.update(metadata)
            if self.settings.langfuse_capture_content:
                metrics.input_content = telemetry_content({"message": request.message, "chain": request.chain,
                    "parameters": request.parameters.model_dump(exclude_none=True)})
        with attributes(
            session_id=str(request.session_id),
            user_id=hashlib.sha256(("smart-money:" + principal).encode()).hexdigest(),
            metadata=metadata,
        ):
            if self.lf is not None:
                try:
                    self.lf.update_current_span(
                        input=telemetry_content({
                            "message_chars": len(request.message),
                            "chain": request.chain,
                            "parameter_names": sorted(request.parameters.model_dump(exclude_none=True)),
                            "content_policy": "full_content" if self.settings.langfuse_capture_content else "summary_only",
                            **({"message": request.message, "parameters": request.parameters.model_dump(exclude_none=True)}
                               if self.settings.langfuse_capture_content else {}),
                        })
                    )
                except Exception as exc:
                    logger.warning("langfuse_input_failed error_type=%s", type(exc).__name__)
            yield

    def finish_request(self, span, body, http_status, elapsed):
        failed = body.get("status") == "error" or http_status >= 400
        degraded = body.get("status") == "partial"
        summary = {
            key: body.get(key) for key in ("request_id", "session_id", "code", "status", "intent", "scenario")
        }
        summary.update(
            {
                key: body[key]
                for key in ("demo_mode", "input_guard_enabled", "unknown_fallback_enabled")
                if key in body
            }
        )
        summary.update(
            {
                "http_status": http_status,
                "request_failed": failed,
                "request_degraded": degraded,
                "duration_ms": round(elapsed * 1000, 3),
                "returned_count": (body.get("meta") or {}).get("returned_count", 0),
                "data_source": (body.get("meta") or {}).get("data_source"),
                "rag_mode": (body.get("meta") or {}).get("rag_mode") or self.settings.rag_mode,
                "source_request_id": (body.get("meta") or {}).get("source_request_id"),
                "rag_diagnostics": (body.get("meta") or {}).get("rag_diagnostics"),
                "batch_id": (body.get("meta") or {}).get("batch_id"),
                "window_days": (body.get("meta") or {}).get("window_days"),
                "model_mode": self.settings.model_mode,
            }
        )
        metrics = _METRICS.get()
        if metrics is not None:
            summary.update(
                {
                    "model_attempts": metrics.attempts,
                    "usage_reports": metrics.usage_reports,
                    "usage_complete": metrics.attempts > 0 and all(count == metrics.attempts for count in metrics.reports.values()),
                    **{
                        "known_" + key + "_tokens": value if metrics.reports[key] else None
                        for key, value in metrics.tokens.items()
                    },
                }
            )
            summary.update(metrics.request_metadata)
        records = _CAPTURE.get()
        if records is not None:
            records.append({**summary, **(metrics.snapshot() if metrics is not None else {}),
                            "trace_id": current_trace_id(),
                            "observation_id": span.span.id if span.span is not None else None})
        # Manual front-end calls get a Dataset experiment too. Evaluator requests
        # are linked after their SQL correctness grading, avoiding duplicate runs.
        if (self.experiment_worker is not None and metrics is not None and metrics.input_content
                and not _COMPARISON.get().get("eval_run_id") and span.span is not None):
            try:
                self.experiment_queue.put_nowait({
                    "summary": {**summary, "trace_id": current_trace_id(), "observation_id": span.span.id},
                    "input": metrics.input_content, "body": body.get("response_content") or {},
                })
            except asyncio.QueueFull:
                logger.warning("langfuse_experiment_queue_full")
        span.update(
            output=telemetry_content(body.get("response_content")) if self.settings.langfuse_capture_content and body.get("response_content") is not None else summary,
            metadata=summary,
            level="ERROR" if failed else ("WARNING" if degraded else "DEFAULT"),
            status_message=body.get("code"),
        )
        logger.info("request_observed %s", json.dumps(summary, ensure_ascii=False))
        if self.lf is not None and current_trace_id() and span.span is not None:
            for name, value in (("request_failed", failed), ("request_degraded", degraded)):
                try:
                    self.lf.create_score(
                        trace_id=current_trace_id(),
                        observation_id=span.span.id,
                        name=name,
                        value=int(value),
                        data_type="BOOLEAN",
                        environment=self.settings.environment,
                    )
                except Exception as exc:
                    logger.warning("langfuse_score_failed error_type=%s", type(exc).__name__)

    @staticmethod
    def _clean(item):
        UUID(item["event_id"])
        event = item["event_name"]
        if not isinstance(event, str) or len(event) > 80 or not event.replace("_", "").isalnum():
            raise ValueError("invalid audit event name")
        fields = item.get("details") or {}
        if not isinstance(fields, dict):
            raise ValueError("invalid audit details")
        clean = {}
        for key, value in fields.items():
            if key not in SAFE_FIELDS or not isinstance(value, (str, int, bool, type(None))):
                continue
            clean[key] = value[:256] if isinstance(value, str) else value
        result = {"event_id": item["event_id"], "event_name": event, "details": clean}
        context = item.get("trace_context")
        if isinstance(context, dict) and re.fullmatch(r"[0-9a-f]{32}", context.get("trace_id", "")):
            result["trace_context"] = {"trace_id": context["trace_id"]}
            if re.fullmatch(r"[0-9a-f]{16}", context.get("parent_span_id", "")):
                result["trace_context"]["parent_span_id"] = context["parent_span_id"]
        experiment = item.get("experiment_attributes")
        if isinstance(experiment, dict):
            result["experiment_attributes"] = {k: v for k, v in experiment.items()
                if k.startswith("langfuse.experiment.") and isinstance(v, (str, int, float, bool))}
        return result

    def emit(self, event, **fields):
        # 阶段3/7：SAFE_FIELDS 白名单先脱敏，再送有界队列；业务不等待外部遥测网络。
        item = self._clean(
            {"event_id": str(uuid4()), "event_name": event, "details": fields, "trace_context": _TRACE.get(),
             "experiment_attributes": current_attributes()}
        )
        logger.info("%s %s", event, json.dumps(item["details"], ensure_ascii=False))
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            self._spool(item)

    def _lock(self):
        # A separate stable inode serializes rotation and append across API workers.
        fd = os.open(self.spool.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _spool(self, item):
        fd = None
        try:
            line = (json.dumps(self._clean(item), ensure_ascii=False) + "\n").encode()
            if len(line) > MAX_EVENT_BYTES:
                logger.error("audit_event_too_large")
                return
            fd = self._lock()
            size = self.spool.stat().st_size if self.spool.exists() else 0
            total = sum(p.stat().st_size for p in self.spool.parent.glob("audit-*.jsonl"))
            if total + len(line) > MAX_SPOOL_TOTAL:
                # Telemetry cannot consume an unbounded disk budget during an outage.
                logger.error("audit_spool_budget_exhausted")
                return
            if size + len(line) > MAX_SPOOL_FILE:
                self.spool.replace(self.spool.parent / f"audit-{uuid4().hex}.replay.jsonl")
            output_fd = os.open(self.spool, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
            with os.fdopen(output_fd, "ab") as output:
                output.write(line)
        except (OSError, ValueError, KeyError):
            logger.error("audit_spool_failed")
        finally:
            if fd is not None:
                os.close(fd)

    def _send_lf(self, item):
        if self.lf:
            from opentelemetry import trace

            with self.lf.start_as_current_observation(
                name=item["event_name"],
                as_type="span",
                metadata=item["details"],
                trace_context=item.get("trace_context"),
            ):
                trace.get_current_span().set_attributes(item.get("experiment_attributes") or {})

    async def _deliver(self, item):
        # Langfuse's own bounded exporter is independent of the audit database.
        # A database outage must not hide the corresponding request failure trace.
        if self.lf:
            try:
                await asyncio.to_thread(self._send_lf, item)
            except Exception as exc:
                logger.warning("langfuse_event_failed error_type=%s", type(exc).__name__)
        async with self.db.session.connection() as conn:
            await conn.execute(
                "INSERT INTO smart_money.application_logs(event_id,request_id,event_name,details) "
                "VALUES(%s,%s,%s,%s) ON CONFLICT(event_id) DO NOTHING",
                (
                    item["event_id"],
                    item["details"].get("request_id"),
                    item["event_name"],
                    Jsonb(item["details"]),
                ),
            )

    async def _replay(self):
        fd = None
        try:
            fd = self._lock()
            if self.spool.exists() and self.spool.stat().st_size:
                self.spool.replace(self.spool.parent / f"audit-{uuid4().hex}.replay.jsonl")
        except OSError:
            return
        finally:
            if fd is not None:
                os.close(fd)
        started = monotonic()
        for path in sorted(self.spool.parent.glob("audit-*.replay.jsonl")):
            if monotonic() - started > 1:
                break
            try:
                with path.open("r+", encoding="utf-8") as source:
                    # Another process may already own this file; skip without blocking.
                    fcntl.flock(source.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lines = source.readlines(MAX_SPOOL_FILE + MAX_EVENT_BYTES)
                    if sum(len(line.encode()) for line in lines) > MAX_SPOOL_FILE + MAX_EVENT_BYTES:
                        logger.error("audit_replay_file_too_large")
                        continue
                    count = 0
                    for line in lines[:128]:
                        try:
                            item = self._clean(json.loads(line))
                        except (ValueError, KeyError, TypeError):
                            logger.warning("audit_replay_invalid_record")
                            count += 1
                            continue
                        async with asyncio.timeout(max(0.001, 1 - (monotonic() - started))):
                            await self._deliver(item)
                        count += 1
                    if count == len(lines):
                        path.unlink(missing_ok=True)
                    else:
                        source.seek(0)
                        source.writelines(lines[count:])
                        source.truncate()
            except (OSError, TimeoutError):
                continue
            except Exception as exc:
                logger.warning("audit_replay_failed error_type=%s", type(exc).__name__)
                break

    async def _consume(self):
        # 数据库/遥测故障转入受限磁盘 spool；重启后 _replay 按 event_id 幂等重放。
        while True:
            item = await self.queue.get()
            try:
                await self._deliver(item)
            except asyncio.CancelledError:
                self._spool(item)
                raise
            except Exception as exc:
                logger.warning("telemetry_delivery_failed error_type=%s", type(exc).__name__)
                self._spool(item)
            finally:
                self.queue.task_done()

    async def _consume_experiments(self):
        from smart_money_agent.langfuse_comparison import publish_interactive

        while True:
            job = await self.experiment_queue.get()
            try:
                await asyncio.to_thread(publish_interactive, self.lf, self.settings, job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("langfuse_experiment_failed error_type=%s", type(exc).__name__)
            finally:
                self.experiment_queue.task_done()

    async def close(self):
        if self.experiment_worker is not None:
            try:
                await asyncio.wait_for(self.experiment_queue.join(), 3)
            except TimeoutError:
                logger.warning("langfuse_experiment_flush_timeout")
            self.experiment_worker.cancel()
            try:
                await self.experiment_worker
            except asyncio.CancelledError:
                pass
        try:
            await asyncio.wait_for(self.queue.join(), 3)
        except TimeoutError:
            pass
        if self.worker:
            self.worker.cancel()
            try:
                await self.worker
            except asyncio.CancelledError:
                pass
        while not self.queue.empty():
            self._spool(self.queue.get_nowait())
            self.queue.task_done()
        if self.lf:
            try:
                await asyncio.wait_for(asyncio.to_thread(self.lf.flush), 2)
            except Exception:
                logger.warning("langfuse_flush_failed")
