// Breakwater differential oracle: record every device->host copy.
//
// Force-included (nvcc -include) into ORACLE builds only, never into a
// graded build. After it, cudaMemcpy / cudaMemcpyAsync / cudaMemcpy2D in the
// hidden test, the solution and any header they include (thrust/CUB copies
// included) go through wrappers that perform the copy unchanged and, when it is
// device->host, append [u64 length][bytes] to the file named by BW_D2H_DUMP.
// Async copies are synchronized on their stream before the bytes are read.
// Running the reference and a mutant on the same inputs then compares what the
// test actually read back, independent of the test's own checker.
#pragma once
#include <cuda_runtime.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>

static inline FILE* bw_d2h_file() {
    static FILE* f = nullptr;
    static bool init = false;
    if (!init) {
        init = true;
        const char* p = std::getenv("BW_D2H_DUMP");
        if (p && *p) f = std::fopen(p, "ab");
    }
    return f;
}

static inline void bw_d2h_record(const void* host, size_t n) {
    FILE* f = bw_d2h_file();
    if (!f || !host) return;
    uint64_t len = (uint64_t)n;
    std::fwrite(&len, sizeof len, 1, f);
    std::fwrite(host, 1, n, f);
    std::fflush(f);
}

static inline bool bw_is_d2h(void* dst, const void* src, cudaMemcpyKind kind) {
    if (kind == cudaMemcpyDeviceToHost) return true;
    if (kind != cudaMemcpyDefault) return false;
    cudaPointerAttributes s{}, d{};
    bool ok = cudaPointerGetAttributes(&s, src) == cudaSuccess &&
              cudaPointerGetAttributes(&d, dst) == cudaSuccess;
    cudaGetLastError();   // never leave a sticky error behind for the test to see
    return ok && (s.type == cudaMemoryTypeDevice || s.type == cudaMemoryTypeManaged) &&
           d.type != cudaMemoryTypeDevice;
}

static inline cudaError_t bw_cudaMemcpy(void* dst, const void* src, size_t n, cudaMemcpyKind kind) {
    cudaError_t e = (cudaMemcpy)(dst, src, n, kind);
    if (e == cudaSuccess && bw_is_d2h(dst, src, kind)) bw_d2h_record(dst, n);
    return e;
}

static inline cudaError_t bw_cudaMemcpyAsync(void* dst, const void* src, size_t n,
                                             cudaMemcpyKind kind, cudaStream_t st = 0) {
    cudaError_t e = (cudaMemcpyAsync)(dst, src, n, kind, st);
    if (e == cudaSuccess && bw_is_d2h(dst, src, kind)) {
        cudaStreamCaptureStatus cs = cudaStreamCaptureStatusNone;
        cudaStreamIsCapturing(st, &cs);
        if (cs == cudaStreamCaptureStatusNone && cudaStreamSynchronize(st) == cudaSuccess)
            bw_d2h_record(dst, n);
        cudaGetLastError();
    }
    return e;
}

static inline cudaError_t bw_cudaMemcpy2D(void* dst, size_t dpitch, const void* src, size_t spitch,
                                          size_t width, size_t height, cudaMemcpyKind kind) {
    cudaError_t e = (cudaMemcpy2D)(dst, dpitch, src, spitch, width, height, kind);
    if (e == cudaSuccess && bw_is_d2h(dst, src, kind))
        for (size_t r = 0; r < height; ++r) bw_d2h_record((const char*)dst + r * dpitch, width);
    return e;
}

#define cudaMemcpy bw_cudaMemcpy
#define cudaMemcpyAsync bw_cudaMemcpyAsync
#define cudaMemcpy2D bw_cudaMemcpy2D
