"""OpenTelemetry tracing: one trace per trial, opt-in with BW_TRACING=1.

Off (the default) it costs one attribute check per call site: nothing from
opentelemetry is imported, `span()` returns a null context manager, and the
helpers return None.

On, spans go through a BatchSpanProcessor to the OTLP gRPC exporter
(OTEL_EXPORTER_OTLP_ENDPOINT, service name OTEL_SERVICE_NAME). Export runs on
the processor's background thread with a short timeout, so an unreachable
collector costs dropped spans and a logged warning, never a blocked claim.

Trace shape (deploy/contract.md):
  trial.enqueue                       db.create_experiment, one root per trial;
                                      its traceparent -> trials.trace_context
    trial.claim                       per attempt, on the worker (DB round-trip)
      trial.execute                   run_trial
        artifacts.store               runner, storing the attempt's artifacts
      ledger.submit                   submit_result (bw.accepted)
"""
from __future__ import annotations

import contextlib
import os
import threading

from .config import CFG

_lock = threading.Lock()
_init_lock = threading.Lock()
_provider = None          # opentelemetry.sdk.trace.TracerProvider once set up
_tracer = None
_setup_failed = False
_default_service = "breakwater"


def set_service_name(name: str) -> None:
    """Default service name for this process (OTEL_SERVICE_NAME wins). Call before first use."""
    global _default_service
    _default_service = name


def setup(service_name: str | None = None, exporter=None):
    """Install a tracer provider for this process and return the tracer.
    exporter=None: OTLP gRPC with batching (production). Any other SpanExporter
    (tests: InMemorySpanExporter) is attached synchronously, and replaces a
    provider installed earlier in the process."""
    global _provider, _tracer
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    name = os.environ.get("OTEL_SERVICE_NAME") or service_name or _default_service
    provider = TracerProvider(resource=Resource.create({"service.name": name}))
    if exporter is None:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        kw = {}
        if "OTEL_BSP_MAX_QUEUE_SIZE" not in os.environ:
            kw["max_queue_size"] = 16384      # an experiment enqueues a span per trial
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=5), **kw))
    else:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    with _lock:
        old, _provider, _tracer = _provider, provider, provider.get_tracer("breakwater")
    if old is not None:
        _shutdown_provider(old, 1.0)
    return _tracer


def tracer():
    """The tracer, or None when tracing is off. Sets itself up on first use if BW_TRACING=1."""
    global _setup_failed
    if _tracer is not None or not CFG.tracing or _setup_failed:
        return _tracer
    with _init_lock:
        if _tracer is not None or _setup_failed:
            return _tracer
        try:
            return setup()
        except Exception as e:   # tracing must never take the process down
            _setup_failed = True
            print(f"[tracing] disabled: {e!r}", flush=True)
            return None


def enabled() -> bool:
    return tracer() is not None


def shutdown(timeout: float = 2.0) -> None:
    """Flush and drop the provider, never waiting longer than `timeout` (a dead
    collector must not eat a pod's termination grace period). Afterwards tracing
    is governed by BW_TRACING again, as in a fresh process."""
    global _provider, _tracer
    with _lock:
        old, _provider, _tracer = _provider, None, None
    if old is not None:
        _shutdown_provider(old, timeout)


def reset() -> None:
    """Tests: drop the provider (see shutdown)."""
    shutdown(1.0)


def _shutdown_provider(provider, timeout: float) -> None:
    def run():
        try:
            provider.force_flush(int(timeout * 1000))
            provider.shutdown()
        except Exception:
            pass
    t = threading.Thread(target=run, daemon=True, name="bw-otel-shutdown")
    t.start()
    t.join(timeout)


# ---------------------------------------------------------------- spans

def span(name: str, attributes: dict | None = None, context=None):
    """Context manager for a span made current for its body; yields the span, or
    None when tracing is off. context: explicit parent (see context_from)."""
    t = tracer()
    if t is None:
        return contextlib.nullcontext()
    return t.start_as_current_span(name, context=context,
                                   attributes=_clean(attributes))


def record_span(name: str, parent, start_ns: int, end_ns: int,
                attributes: dict | None = None):
    """A span that already happened (start/end in time.time_ns()). Returns a
    context whose current span is it, to parent later spans on; None if off."""
    t = tracer()
    if t is None:
        return None
    from opentelemetry import trace
    sp = t.start_span(name, context=parent, attributes=_clean(attributes), start_time=start_ns)
    sp.end(end_time=end_ns)
    return trace.set_span_in_context(sp, parent)


def set_attributes(sp, attributes: dict) -> None:
    if sp is not None:
        sp.set_attributes(_clean(attributes))


def traceparent_of(sp) -> str | None:
    """W3C traceparent header value for a span."""
    from opentelemetry import trace
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
    carrier: dict = {}
    TraceContextTextMapPropagator().inject(carrier, context=trace.set_span_in_context(sp))
    return carrier.get("traceparent")


def context_from(traceparent: str | None):
    """Parent context from a stored traceparent. None when tracing is off; an
    empty context (a new root) when the trial has no or an invalid traceparent."""
    if tracer() is None:
        return None
    from opentelemetry.context import Context
    if not traceparent:
        return Context()
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
    return TraceContextTextMapPropagator().extract({"traceparent": traceparent})


@contextlib.contextmanager
def enqueue_spans(experiment_id: str, trials: list[dict]):
    """One short `trial.enqueue` root span per trial, covering the enqueue
    transaction. Yields the traceparents, aligned with `trials` (all None when
    tracing is off or the trial already carries a trace_context)."""
    t = tracer()
    if t is None:
        yield [None] * len(trials)
        return
    from opentelemetry.context import Context
    from opentelemetry.trace import Status, StatusCode
    spans, tps = [], []
    for tr in trials:
        if tr.get("trace_context"):
            tps.append(None)
            continue
        sp = t.start_span("trial.enqueue", context=Context(), attributes={
            "bw.trial_id": tr["trial_id"], "bw.experiment_id": experiment_id})
        spans.append(sp)
        tps.append(traceparent_of(sp))
    try:
        yield tps
    except BaseException as e:
        for sp in spans:
            sp.record_exception(e)
            sp.set_status(Status(StatusCode.ERROR, str(e)[:200]))
        raise
    finally:
        for sp in spans:
            sp.end()


def _clean(attributes: dict | None) -> dict | None:
    if not attributes:
        return attributes
    return {k: v for k, v in attributes.items() if v is not None}
