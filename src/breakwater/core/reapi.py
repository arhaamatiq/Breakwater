"""REAPI v2 gRPC execution client for Breakwater's Rust/Tokio backend (`breakwater-exec`).

Speaks standard Bazel/Buck2 Remote Execution API v2 over gRPC (`Capabilities`,
`ContentAddressableStorage`, `Execution`), so any compliant REAPI v2 server
(breakwater-exec, NativeLink, Buildbarn) works through the same wire interface.

Caching semantics:
  - Deterministic `solve` phases may use the Action Cache and in-flight
    coalescing (`BW_REAPI_CACHE_SOLVE=1`, default) so identical solution+input
    work is computed once across stages and re-runs.
  - `verify` and `leaky` phases ALWAYS set `do_not_cache=True` and
    `skip_cache_lookup=True`: caching never conceals verifier nondeterminism,
    flakiness, environment sensitivity, or stateful grader bugs.
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import shutil
import sys
import threading
from dataclasses import dataclass

from .config import CFG

DIGEST_SHA256 = 1

# ------------------------------------------------------------------ minimal proto3 codec


def _varint(n: int) -> bytes:
    if n < 0:
        n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("truncated varint")


def _field_varint(num: int, val: int) -> bytes:
    if not val:
        return b""
    return _varint((num << 3) | 0) + _varint(val)


def _field_bytes(num: int, data: bytes) -> bytes:
    if not data:
        return b""
    return _varint((num << 3) | 2) + _varint(len(data)) + data


def _field_str(num: int, text: str) -> bytes:
    return _field_bytes(num, text.encode("utf-8")) if text else b""


def _field_msg(num: int, encoded: bytes) -> bytes:
    return _varint((num << 3) | 2) + _varint(len(encoded)) + encoded


def _iter_fields(buf: bytes):
    pos, end = 0, len(buf)
    while pos < end:
        tag, pos = _read_varint(buf, pos)
        fnum, wtype = tag >> 3, tag & 0x7
        if wtype == 0:
            v, pos = _read_varint(buf, pos)
            yield fnum, wtype, v
        elif wtype == 1:
            yield fnum, wtype, buf[pos:pos + 8]
            pos += 8
        elif wtype == 2:
            ln, pos = _read_varint(buf, pos)
            yield fnum, wtype, buf[pos:pos + ln]
            pos += ln
        elif wtype == 5:
            yield fnum, wtype, buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wtype}")


def _to_i32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


# ------------------------------------------------------------------ REAPI v2 messages


@dataclass(frozen=True)
class Digest:
    hash: str
    size_bytes: int

    def encode(self) -> bytes:
        return _field_str(1, self.hash) + _field_varint(2, self.size_bytes)

    @classmethod
    def decode(cls, raw: bytes) -> "Digest":
        h, sz = "", 0
        for fnum, wt, v in _iter_fields(raw):
            if fnum == 1 and wt == 2:
                h = v.decode("utf-8")
            elif fnum == 2 and wt == 0:
                sz = v
        return cls(h, sz)

    @classmethod
    def of(cls, data: bytes) -> "Digest":
        return cls(hashlib.sha256(data).hexdigest(), len(data))


def _enc_platform(props: dict[str, str]) -> bytes:
    out = bytearray()
    for k in sorted(props):
        prop = _field_str(1, k) + _field_str(2, props[k])
        out += _field_msg(1, prop)
    return bytes(out)


def _enc_directory(files: dict[str, tuple[Digest, bool]]) -> bytes:
    out = bytearray()
    for name in sorted(files):
        digest, is_exec = files[name]
        node = _field_str(1, name) + _field_msg(2, digest.encode()) + _field_varint(4, int(is_exec))
        out += _field_msg(1, node)
    return bytes(out)


def _enc_command(argv: list[str], env: dict[str, str], output_paths: list[str],
                 platform: dict[str, str]) -> bytes:
    out = bytearray()
    for a in argv:
        out += _field_str(1, a)
    for k in sorted(env):
        ev = _field_str(1, k) + _field_str(2, str(env[k]))
        out += _field_msg(2, ev)
    for p in sorted(output_paths):
        out += _field_str(3, p)  # output_files (REAPI v2.0 compat)
        out += _field_str(7, p)  # output_paths (REAPI v2.1+)
    if platform:
        out += _field_msg(5, _enc_platform(platform))
    return bytes(out)


def _enc_action(cmd_digest: Digest, root_digest: Digest, *, timeout_s: float,
                do_not_cache: bool, platform: dict[str, str]) -> bytes:
    out = bytearray()
    out += _field_msg(1, cmd_digest.encode())
    out += _field_msg(2, root_digest.encode())
    if timeout_s > 0:
        secs = int(timeout_s)
        nanos = int((timeout_s - secs) * 1_000_000_000)
        dur = _field_varint(1, secs) + _field_varint(2, nanos)
        out += _field_msg(6, dur)
    if do_not_cache:
        out += _field_varint(7, 1)
    if platform:
        out += _field_msg(10, _enc_platform(platform))
    return bytes(out)


def _decode_status(raw: bytes) -> tuple[int, str]:
    code, msg = 0, ""
    for fnum, wt, v in _iter_fields(raw):
        if fnum == 1 and wt == 0:
            code = _to_i32(v)
        elif fnum == 2 and wt == 2:
            msg = v.decode("utf-8", errors="replace")
    return code, msg


def _decode_action_result(raw: bytes) -> dict:
    exit_code = 0
    stdout_raw = stderr_raw = b""
    stdout_digest = stderr_digest = None
    output_files: dict[str, tuple[Digest | None, bytes]] = {}
    for fnum, wt, v in _iter_fields(raw):
        if fnum == 2 and wt == 2:
            path, d, contents = "", None, b""
            for sf, swt, sv in _iter_fields(v):
                if sf == 1 and swt == 2:
                    path = sv.decode("utf-8")
                elif sf == 2 and swt == 2:
                    d = Digest.decode(sv)
                elif sf == 5 and swt == 2:
                    contents = sv
            if path:
                output_files[path] = (d, contents)
        elif fnum == 4 and wt == 0:
            exit_code = _to_i32(v)
        elif fnum == 5 and wt == 2:
            stdout_raw = v
        elif fnum == 6 and wt == 2:
            stdout_digest = Digest.decode(v)
        elif fnum == 7 and wt == 2:
            stderr_raw = v
        elif fnum == 8 and wt == 2:
            stderr_digest = Digest.decode(v)
    return {
        "exit_code": exit_code,
        "stdout_raw": stdout_raw,
        "stdout_digest": stdout_digest,
        "stderr_raw": stderr_raw,
        "stderr_digest": stderr_digest,
        "output_files": output_files,
    }


def _decode_execute_response(raw: bytes) -> dict:
    result = None
    cached_result = False
    status_code, status_msg = 0, ""
    for fnum, wt, v in _iter_fields(raw):
        if fnum == 1 and wt == 2:
            result = _decode_action_result(v)
        elif fnum == 2 and wt == 0:
            cached_result = bool(v)
        elif fnum == 3 and wt == 2:
            status_code, status_msg = _decode_status(v)
    return {
        "result": result,
        "cached_result": cached_result,
        "status_code": status_code,
        "status_msg": status_msg,
    }


def _decode_operation(raw: bytes) -> tuple[bool, dict | None, tuple[int, str] | None]:
    done = False
    exec_resp = None
    op_err = None
    for fnum, wt, v in _iter_fields(raw):
        if fnum == 3 and wt == 0:
            done = bool(v)
        elif fnum == 4 and wt == 2:
            op_err = _decode_status(v)
        elif fnum == 5 and wt == 2:
            # google.protobuf.Any: field 1 = type_url, field 2 = value
            for af, awt, av in _iter_fields(v):
                if af == 2 and awt == 2:
                    exec_resp = _decode_execute_response(av)
    return done, exec_resp, op_err


# ------------------------------------------------------------------ gRPC client


def _normalize_target(endpoint: str) -> str:
    for prefix in ("http://", "https://", "grpc://", "grpcs://"):
        if endpoint.startswith(prefix):
            return endpoint[len(prefix):]
    return endpoint


class ReapiClient:
    """Thread-safe REAPI v2 client over a single multiplexed HTTP/2 gRPC channel."""

    def __init__(self, endpoint: str | None = None, instance_name: str | None = None):
        import grpc

        self.endpoint = endpoint or CFG.reapi_endpoint
        self.instance_name = CFG.reapi_instance if instance_name is None else instance_name
        opts = [
            ("grpc.max_send_message_length", 64 * 1024 * 1024),
            ("grpc.max_receive_message_length", 64 * 1024 * 1024),
            ("grpc.keepalive_time_ms", 30_000),
            ("grpc.keepalive_timeout_ms", 10_000),
        ]
        self._channel = grpc.insecure_channel(_normalize_target(self.endpoint), options=opts)
        ident = lambda b: b
        self._caps = self._channel.unary_unary(
            "/build.bazel.remote.execution.v2.Capabilities/GetCapabilities",
            request_serializer=ident,
            response_deserializer=ident,
        )
        self._find_missing = self._channel.unary_unary(
            "/build.bazel.remote.execution.v2.ContentAddressableStorage/FindMissingBlobs",
            request_serializer=ident,
            response_deserializer=ident,
        )
        self._batch_update = self._channel.unary_unary(
            "/build.bazel.remote.execution.v2.ContentAddressableStorage/BatchUpdateBlobs",
            request_serializer=ident,
            response_deserializer=ident,
        )
        self._batch_read = self._channel.unary_unary(
            "/build.bazel.remote.execution.v2.ContentAddressableStorage/BatchReadBlobs",
            request_serializer=ident,
            response_deserializer=ident,
        )
        self._execute = self._channel.unary_stream(
            "/build.bazel.remote.execution.v2.Execution/Execute",
            request_serializer=ident,
            response_deserializer=ident,
        )

    def close(self) -> None:
        self._channel.close()

    def get_capabilities(self, timeout: float = 5.0) -> dict:
        req = _field_str(1, self.instance_name)
        raw = self._caps(req, timeout=timeout)
        exec_enabled = False
        low_ver = high_ver = ""
        for fnum, wt, v in _iter_fields(raw):
            if fnum == 2 and wt == 2:
                for sf, swt, sv in _iter_fields(v):
                    if sf == 2 and swt == 0:
                        exec_enabled = bool(sv)
            elif fnum in (4, 5) and wt == 2:
                maj = minor = patch = 0
                for sf, swt, sv in _iter_fields(v):
                    if sf == 1 and swt == 0:
                        maj = sv
                    elif sf == 2 and swt == 0:
                        minor = sv
                    elif sf == 3 and swt == 0:
                        patch = sv
                ver = f"{maj}.{minor}.{patch}"
                if fnum == 4:
                    low_ver = ver
                else:
                    high_ver = ver
        return {"exec_enabled": exec_enabled, "low_api": low_ver, "high_api": high_ver}

    def upload_missing(self, blobs: dict[Digest, bytes], timeout: float = 30.0) -> None:
        if not blobs:
            return
        req = bytearray(_field_str(1, self.instance_name))
        for d in blobs:
            req += _field_msg(2, d.encode())
        req += _field_varint(3, DIGEST_SHA256)
        raw = self._find_missing(bytes(req), timeout=timeout)

        missing: list[Digest] = []
        for fnum, wt, v in _iter_fields(raw):
            if fnum == 2 and wt == 2:
                missing.append(Digest.decode(v))
        if not missing:
            return

        # Batch upload missing blobs (chunked to stay safely under 4 MiB batch ceiling).
        batch: list[tuple[Digest, bytes]] = []
        batch_bytes = 0
        for d in missing:
            data = blobs[d]
            if batch and batch_bytes + len(data) > 3 * 1024 * 1024:
                self._send_batch_update(batch, timeout)
                batch, batch_bytes = [], 0
            batch.append((d, data))
            batch_bytes += len(data)
        if batch:
            self._send_batch_update(batch, timeout)

    def _send_batch_update(self, items: list[tuple[Digest, bytes]], timeout: float) -> None:
        req = bytearray(_field_str(1, self.instance_name))
        for d, data in items:
            item = _field_msg(1, d.encode()) + _field_bytes(2, data)
            req += _field_msg(2, item)
        req += _field_varint(5, DIGEST_SHA256)
        self._batch_update(bytes(req), timeout=timeout)

    def read_blobs(self, digests: list[Digest], timeout: float = 30.0) -> dict[Digest, bytes]:
        if not digests:
            return {}
        req = bytearray(_field_str(1, self.instance_name))
        for d in digests:
            req += _field_msg(2, d.encode())
        req += _field_varint(4, DIGEST_SHA256)
        raw = self._batch_read(bytes(req), timeout=timeout)
        out: dict[Digest, bytes] = {}
        for fnum, wt, v in _iter_fields(raw):
            if fnum == 1 and wt == 2:
                d, data = None, b""
                for sf, swt, sv in _iter_fields(v):
                    if sf == 1 and swt == 2:
                        d = Digest.decode(sv)
                    elif sf == 2 and swt == 2:
                        data = sv
                if d is not None:
                    out[d] = data
        return out

    def execute(
        self,
        action_digest: Digest,
        *,
        skip_cache_lookup: bool,
        client_id: str | None = None,
        timeout: float = 90.0,
    ) -> dict:
        req = bytearray(_field_str(1, self.instance_name))
        if skip_cache_lookup:
            req += _field_varint(3, 1)
        req += _field_msg(6, action_digest.encode())
        req += _field_varint(9, DIGEST_SHA256)

        metadata = (("x-breakwater-client", client_id),) if client_id else ()
        final_resp = None
        for raw_op in self._execute(bytes(req), timeout=timeout, metadata=metadata):
            done, exec_resp, op_err = _decode_operation(raw_op)
            if done:
                if op_err is not None and op_err[0] != 0:
                    raise RuntimeError(f"REAPI operation error ({op_err[0]}): {op_err[1]}")
                final_resp = exec_resp
                break
        if final_resp is None:
            raise RuntimeError("REAPI Execute stream ended without a completed Operation")
        return final_resp


# ------------------------------------------------------------------ process-wide pool & runner hook

_client_lock = threading.Lock()
_clients: dict[tuple[str, str], ReapiClient] = {}
_stats_lock = threading.Lock()
_stats = {"calls": 0, "cache_hits": 0}


def get_client(endpoint: str | None = None, instance: str | None = None) -> ReapiClient:
    ep = endpoint or CFG.reapi_endpoint
    inst = CFG.reapi_instance if instance is None else instance
    key = (ep, inst)
    with _client_lock:
        cli = _clients.get(key)
        if cli is None:
            cli = ReapiClient(ep, inst)
            _clients[key] = cli
        return cli


def stats() -> dict[str, int]:
    with _stats_lock:
        return dict(_stats)


def reset_stats() -> None:
    with _stats_lock:
        _stats["calls"] = 0
        _stats["cache_hits"] = 0


def find_binary() -> str | None:
    """Locate the `breakwater-exec` Rust binary if built or installed on PATH."""
    env_bin = os.environ.get("BW_REAPI_BINARY")
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return env_bin
    on_path = shutil.which("breakwater-exec")
    if on_path:
        return on_path
    repo_root = pathlib.Path(__file__).resolve().parents[3]
    for profile in ("release", "debug"):
        cand = repo_root / "rust" / "target" / profile / "breakwater-exec"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def run_phase(
    files: dict[str, str],
    env: dict,
    label: str,
    timeout: float,
    fetch: str,
    *,
    entry: str,
    cacheable: bool,
    client_id: str | None = None,
) -> tuple[bytes, bytes | None, bool]:
    """Execute one Breakwater trial phase through a REAPI v2 server.

    Returns (combined_logs, fetched_file_bytes, cached_result).
    Raises RuntimeError on transport/infra/timeout failure (mapped to TrialExecutionError).
    """
    client = get_client()
    blobs: dict[Digest, bytes] = {}
    dir_files: dict[str, tuple[Digest, bool]] = {}
    for name, content in files.items():
        raw = content.encode("utf-8")
        d = Digest.of(raw)
        blobs[d] = raw
        dir_files[name] = (d, False)

    dir_bytes = _enc_directory(dir_files)
    root_digest = Digest.of(dir_bytes)
    blobs[root_digest] = dir_bytes

    py_bin = CFG.reapi_python or sys.executable
    platform_props = {
        "breakwater.mount_work": "true",
        "network": "off",
    }
    if CFG.subprocess_mem_mb > 0:
        platform_props["breakwater.mem_mb"] = str(CFG.subprocess_mem_mb)

    cmd_env = {k: str(v) for k, v in env.items()}
    cmd_bytes = _enc_command(
        [py_bin, "-S", f"/work/{entry}"],
        cmd_env,
        [fetch],
        platform_props,
    )
    cmd_digest = Digest.of(cmd_bytes)
    blobs[cmd_digest] = cmd_bytes

    action_bytes = _enc_action(
        cmd_digest,
        root_digest,
        timeout_s=timeout,
        do_not_cache=not cacheable,
        platform=platform_props,
    )
    action_digest = Digest.of(action_bytes)
    blobs[action_digest] = action_bytes

    client.upload_missing(blobs, timeout=max(30.0, timeout))
    resp = client.execute(
        action_digest,
        skip_cache_lookup=not cacheable,
        client_id=client_id,
        timeout=timeout + 30.0,
    )

    with _stats_lock:
        _stats["calls"] += 1
        if resp["cached_result"]:
            _stats["cache_hits"] += 1

    if resp["status_code"] != 0 or resp["result"] is None:
        raise RuntimeError(
            f"{label}: REAPI execution error code={resp['status_code']} msg={resp['status_msg']!r}"
        )

    ar = resp["result"]
    to_fetch: list[Digest] = []
    stdout_bytes = ar["stdout_raw"]
    stderr_bytes = ar["stderr_raw"]
    if not stdout_bytes and ar["stdout_digest"] and ar["stdout_digest"].size_bytes > 0:
        to_fetch.append(ar["stdout_digest"])
    if not stderr_bytes and ar["stderr_digest"] and ar["stderr_digest"].size_bytes > 0:
        to_fetch.append(ar["stderr_digest"])

    fetched_data: bytes | None = None
    out_entry = ar["output_files"].get(fetch)
    out_digest = None
    if out_entry is not None:
        out_digest, inline = out_entry
        if inline:
            fetched_data = inline
        elif out_digest is not None:
            to_fetch.append(out_digest)

    if to_fetch:
        fetched_map = client.read_blobs(to_fetch, timeout=30.0)
        if not stdout_bytes and ar["stdout_digest"] in fetched_map:
            stdout_bytes = fetched_map[ar["stdout_digest"]]
        if not stderr_bytes and ar["stderr_digest"] in fetched_map:
            stderr_bytes = fetched_map[ar["stderr_digest"]]
        if fetched_data is None and out_digest in fetched_map:
            fetched_data = fetched_map[out_digest]

    logs = stdout_bytes + stderr_bytes
    if ar["exit_code"] != 0 or fetched_data is None:
        raise RuntimeError(
            f"{label}: harness failed exit={ar['exit_code']} logs={logs[-500:]!r}"
        )
    return logs, fetched_data, bool(resp["cached_result"])
