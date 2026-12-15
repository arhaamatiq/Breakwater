"""Central config. Everything overridable via BW_* env vars."""
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Config:
    dsn: str = field(default_factory=lambda: os.environ.get(
        "BW_DSN", "postgresql://breakwater:breakwater@127.0.0.1:55432/breakwater"))
    # Artifact store: file://<dir> (default, no services needed) or s3://<bucket>,
    # which uses the BW_S3_* endpoint/credentials below (MinIO in docker-compose).
    artifacts: str = field(default_factory=lambda: os.environ.get(
        "BW_ARTIFACTS", "file://~/.breakwater/artifacts"))
    s3_endpoint: str = field(default_factory=lambda: os.environ.get(
        "BW_S3_ENDPOINT", "http://127.0.0.1:59000"))
    s3_key: str = field(default_factory=lambda: os.environ.get("BW_S3_KEY", "breakwater"))
    s3_secret: str = field(default_factory=lambda: os.environ.get("BW_S3_SECRET", "breakwater123"))

    lease_seconds: float = field(default_factory=lambda: float(os.environ.get("BW_LEASE_SECONDS", "6")))
    heartbeat_seconds: float = field(default_factory=lambda: float(os.environ.get("BW_HEARTBEAT_SECONDS", "2")))
    reaper_interval: float = field(default_factory=lambda: float(os.environ.get("BW_REAPER_INTERVAL", "1")))
    worker_dead_after: float = field(default_factory=lambda: float(os.environ.get("BW_WORKER_DEAD_AFTER", "8")))

    worker_concurrency: int = field(default_factory=lambda: int(os.environ.get("BW_WORKER_CONCURRENCY", "3")))
    max_attempts: int = field(default_factory=lambda: int(os.environ.get("BW_MAX_ATTEMPTS", "5")))
    trial_timeout: float = field(default_factory=lambda: float(os.environ.get("BW_TRIAL_TIMEOUT", "60")))
    docker_image: str = field(default_factory=lambda: os.environ.get("BW_DOCKER_IMAGE", "python:3.11-slim"))
    # Where the split solve/verify harness runs: "docker" (one container per
    # phase; local dev), "subprocess" (a fresh temp dir + sys.executable with
    # rlimits; for Kubernetes, where the worker pod itself is the sandbox), or
    # "reapi" (Rust/Tokio REAPI v2 execution backend with CAS, action caching
    # and Linux namespace/OverlayFS isolation).
    executor: str = field(default_factory=lambda: os.environ.get("BW_EXECUTOR", "docker"))
    reapi_endpoint: str = field(default_factory=lambda: os.environ.get(
        "BW_REAPI_ENDPOINT", "127.0.0.1:8980"))
    reapi_instance: str = field(default_factory=lambda: os.environ.get(
        "BW_REAPI_INSTANCE", "breakwater"))
    # Cache deterministic solve phases in the REAPI Action Cache; verify phases
    # always bypass caching so nondeterministic verifiers are never hidden.
    reapi_cache_solve: bool = field(default_factory=lambda: os.environ.get(
        "BW_REAPI_CACHE_SOLVE", "1").strip().lower() in ("1", "true", "yes", "on"))
    reapi_python: str = field(default_factory=lambda: os.environ.get("BW_REAPI_PYTHON", ""))
    # Worker pool: experiments created by this process land in it, and this process's
    # workers claim only from it. Keeps trials away from workers that cannot run them
    # (the nightly audit's container trials vs the cluster's subprocess workers).
    pool: str = field(default_factory=lambda: os.environ.get("BW_POOL", "default"))
    # subprocess executor: address-space cap per phase (docker: 256m RAM + 256m swap)
    subprocess_mem_mb: int = field(default_factory=lambda: int(os.environ.get("BW_SUBPROCESS_MEM_MB", "512")))

    api_host: str = field(default_factory=lambda: os.environ.get("BW_API_HOST", "127.0.0.1"))
    api_port: int = field(default_factory=lambda: int(os.environ.get("BW_API_PORT", "8400")))
    # worker /metrics + /healthz port (0: any free port, <0: disabled)
    metrics_port: int = field(default_factory=lambda: int(os.environ.get("BW_METRICS_PORT", "9100")))
    # OpenTelemetry (OTLP gRPC to OTEL_EXPORTER_OTLP_ENDPOINT); off = no import, no cost
    tracing: bool = field(default_factory=lambda: os.environ.get(
        "BW_TRACING", "0").strip().lower() in ("1", "true", "yes", "on"))

    @property
    def api_url(self) -> str:
        return f"http://{self.api_host}:{self.api_port}"


CFG = Config()
