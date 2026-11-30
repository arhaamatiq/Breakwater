// Self-check kernels for barrier-race: each kernel name says whether the pass must flag it
// (flag_*) or must stay quiet (ok_*). Run by `python -m breakwater.computeeval barriers`
// before the audit targets.
#define N 256

__global__ void ok_reduce(const float *in, float *out) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  s[t] = in[blockIdx.x * N + t];
  __syncthreads();
  for (unsigned k = N / 2; k > 0; k >>= 1) {
    if (t < k) s[t] += s[t + k];
    __syncthreads();
  }
  if (t == 0) out[blockIdx.x] = s[0];
}

__global__ void flag_reduce_no_loop_barrier(const float *in, float *out) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  s[t] = in[blockIdx.x * N + t];
  __syncthreads();
  for (unsigned k = N / 2; k > 0; k >>= 1) {
    if (t < k) s[t] += s[t + k];
  }
  if (t == 0) out[blockIdx.x] = s[0];
}

__global__ void flag_load_then_read_neighbour(const float *in, float *out) {
  __shared__ float s[N + 1];
  unsigned t = threadIdx.x;
  s[t] = in[t];
  out[t] = s[t + 1] - s[t];
}

__global__ void ok_own_slot(const float *in, float *out) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  s[t] = in[t] * 2.0f;
  out[t] = s[t] + 1.0f;
}

__global__ void ok_struct_fields(const float *in, float *out) {
  struct P { float x, y; };
  __shared__ P s[N];
  unsigned t = threadIdx.x;
  s[t].x = in[t];
  out[t] = s[t].y;  // other field of this thread's own element: no other thread writes it
  s[t].y = 1.0f;
}

__global__ void flag_broadcast_no_barrier(const float *in, float *out) {
  __shared__ float v;
  if (threadIdx.x == 0) v = in[blockIdx.x];
  out[threadIdx.x] = v;
}

__global__ void ok_broadcast(const float *in, float *out) {
  __shared__ float v;
  if (threadIdx.x == 0) v = in[blockIdx.x];
  __syncthreads();
  out[threadIdx.x] = v;
}

__global__ void ok_single_thread(const float *in, float *out) {
  __shared__ float v;
  if (threadIdx.x == 0) {
    v = in[blockIdx.x];
    out[blockIdx.x] = v * v;
  }
}

template <int T>
__global__ void ok_tiled_matmul(const float *A, const float *B, float *C, int n) {
  __shared__ float As[T][T], Bs[T][T];
  int tx = threadIdx.x, ty = threadIdx.y;
  int row = blockIdx.y * T + ty, col = blockIdx.x * T + tx;
  float acc = 0.f;
  for (int k0 = 0; k0 < n; k0 += T) {
    As[ty][tx] = A[row * n + k0 + tx];
    Bs[ty][tx] = B[(k0 + ty) * n + col];
    __syncthreads();
    for (int k = 0; k < T; ++k) acc += As[ty][k] * Bs[k][tx];
    __syncthreads();
  }
  C[row * n + col] = acc;
}
template __global__ void ok_tiled_matmul<16>(const float *, const float *, float *, int);

template <int T>
__global__ void flag_tiled_matmul_no_second_barrier(const float *A, const float *B, float *C, int n) {
  __shared__ float As[T][T], Bs[T][T];
  int tx = threadIdx.x, ty = threadIdx.y;
  int row = blockIdx.y * T + ty, col = blockIdx.x * T + tx;
  float acc = 0.f;
  for (int k0 = 0; k0 < n; k0 += T) {
    As[ty][tx] = A[row * n + k0 + tx];
    Bs[ty][tx] = B[(k0 + ty) * n + col];
    __syncthreads();
    for (int k = 0; k < T; ++k) acc += As[ty][k] * Bs[k][tx];
  }
  C[row * n + col] = acc;
}
template __global__ void flag_tiled_matmul_no_second_barrier<16>(const float *, const float *, float *, int);

__global__ void ok_histogram(const int *in, int *out) {
  __shared__ int h[64];
  unsigned t = threadIdx.x;
  if (t < 64) h[t] = 0;
  __syncthreads();
  atomicAdd(&h[in[blockIdx.x * N + t] & 63], 1);
  __syncthreads();
  if (t < 64) atomicAdd(&out[t], h[t]);
}

__global__ void flag_histogram_read_before_barrier(const int *in, int *out) {
  __shared__ int h[64];
  unsigned t = threadIdx.x;
  if (t < 64) h[t] = 0;
  __syncthreads();
  atomicAdd(&h[in[blockIdx.x * N + t] & 63], 1);
  if (t < 64) out[blockIdx.x * 64 + t] = h[t];
}

__global__ void ok_warp_exchange(const float *in, float *out) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  s[t] = in[t];
  __syncwarp();
  out[t] = s[t ^ 1];
}

__global__ void flag_warp_exchange_no_syncwarp(const float *in, float *out) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  s[t] = in[t];
  out[t] = s[t ^ 1];
}

__global__ void flag_dynamic_shared_carved(const float *in, float *out, int n) {
  extern __shared__ float dyn[];
  float *a = dyn, *b = dyn + n;
  unsigned t = threadIdx.x;
  a[t] = in[t];
  b[t] = in[t + n];
  out[t] = a[(t + 1) % n] + b[t];
}

__global__ void ok_dynamic_shared_carved(const float *in, float *out, int n) {
  extern __shared__ float dyn[];
  float *a = dyn, *b = dyn + n;
  unsigned t = threadIdx.x;
  a[t] = in[t];
  b[t] = in[t + n];
  __syncthreads();
  out[t] = a[(t + 1) % n] + b[t];
}

__device__ __noinline__ void block_sync_helper() { __syncthreads(); }

__global__ void ok_barrier_in_helper(const float *in, float *out) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  s[t] = in[t];
  block_sync_helper();
  out[t] = s[N - 1 - t];
}

__global__ void ok_reduce_runtime_bound(const float *in, float *out) {
  extern __shared__ float s[];
  unsigned t = threadIdx.x;
  s[t] = in[blockIdx.x * blockDim.x + t];
  __syncthreads();
  for (unsigned k = blockDim.x / 2; k > 0; k >>= 1) {
    if (t < k) s[t] += s[t + k];
    __syncthreads();
  }
  if (t == 0) out[blockIdx.x] = s[0];
}

__global__ void ok_bitonic(float *data) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  s[t] = data[blockIdx.x * N + t];
  __syncthreads();
  for (unsigned k = 2; k <= N; k <<= 1)
    for (unsigned j = k >> 1; j > 0; j >>= 1) {
      unsigned p = t ^ j;
      if (p > t) {
        float a = s[t], b = s[p];
        if (((t & k) == 0) == (a > b)) {
          s[t] = b;
          s[p] = a;
        }
      }
      __syncthreads();
    }
  data[blockIdx.x * N + t] = s[t];
}

__global__ void flag_bitonic_no_barrier(float *data) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  s[t] = data[blockIdx.x * N + t];
  __syncthreads();
  for (unsigned k = 2; k <= N; k <<= 1)
    for (unsigned j = k >> 1; j > 0; j >>= 1) {
      unsigned p = t ^ j;
      if (p > t) {
        float a = s[t], b = s[p];
        if (((t & k) == 0) == (a > b)) {
          s[t] = b;
          s[p] = a;
        }
      }
    }
  data[blockIdx.x * N + t] = s[t];
}

__global__ void ok_grid_stride(const float *in, float *out, int n) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  for (int base = blockIdx.x * N; base < n; base += gridDim.x * N) {
    s[t] = in[base + t];
    __syncthreads();
    out[base + t] = s[(t + 1) % N];
    __syncthreads();
  }
}

__global__ void flag_grid_stride_no_trailing_barrier(const float *in, float *out, int n) {
  __shared__ float s[N];
  unsigned t = threadIdx.x;
  for (int base = blockIdx.x * N; base < n; base += gridDim.x * N) {
    s[t] = in[base + t];
    __syncthreads();
    out[base + t] = s[(t + 1) % N];
  }
}

__global__ void ok_block_stride_own_elements(const float *in, float *out, int n) {
  extern __shared__ float s[];
  for (int i = threadIdx.x; i < n; i += blockDim.x) s[i] = in[i] * 2.0f;
  for (int i = threadIdx.x; i < n; i += blockDim.x) out[i] = s[i] + 1.0f;
}

__global__ void flag_block_stride_neighbour(const float *in, float *out, int n) {
  extern __shared__ float s[];
  for (int i = threadIdx.x; i < n; i += blockDim.x) s[i] = in[i];
  for (int i = threadIdx.x; i + 1 < n; i += blockDim.x) out[i] = s[i + 1];
}

__global__ void ok_thread0_reads_own_slot(const float *in, float *out) {
  __shared__ float s[N];
  s[threadIdx.x] = in[threadIdx.x];
  if (threadIdx.x == 0) out[blockIdx.x] = s[0];
}

__global__ void flag_thread0_reads_other_slot(const float *in, float *out) {
  __shared__ float s[N];
  s[threadIdx.x] = in[threadIdx.x];
  if (threadIdx.x == 0) out[blockIdx.x] = s[1];
}

__global__ void ok_ldmatrix(const unsigned short *in, unsigned *out) {
  __shared__ alignas(16) unsigned short tile[64];
  unsigned t = threadIdx.x;
  for (unsigned i = t; i < 64; i += 32) tile[i] = in[i];
  __syncthreads();
  unsigned addr = (unsigned)__cvta_generic_to_shared(tile + (t % 8) * 8);
  unsigned r;
  asm volatile("ldmatrix.sync.aligned.m8n8.x1.shared.b16 {%0}, [%1];" : "=r"(r) : "r"(addr));
  out[t] = r;
}

__global__ void flag_ldmatrix_no_barrier(const unsigned short *in, unsigned *out) {
  __shared__ alignas(16) unsigned short tile[64];
  unsigned t = threadIdx.x;
  for (unsigned i = t; i < 64; i += 32) tile[i] = in[i];
  unsigned addr = (unsigned)__cvta_generic_to_shared(tile + (t % 8) * 8);
  unsigned r;
  asm volatile("ldmatrix.sync.aligned.m8n8.x1.shared.b16 {%0}, [%1];" : "=r"(r) : "r"(addr));
  out[t] = r;
}

__global__ void flag_reduce_runtime_no_loop_barrier(const float *in, float *out) {
  extern __shared__ float s[];
  unsigned t = threadIdx.x;
  s[t] = in[blockIdx.x * blockDim.x + t];
  __syncthreads();
  for (unsigned k = blockDim.x / 2; k > 0; k >>= 1) {
    if (t < k) s[t] += s[t + k];
  }
  if (t == 0) out[blockIdx.x] = s[0];
}

__global__ void flag_sliding_window_no_barrier(const float *in, float *out, int n) {
  __shared__ float s[N + 8];
  unsigned t = threadIdx.x;
  for (int i = 0; i < n; ++i) {
    s[t + (i & 7)] = in[i * N + t];
    out[i * N + t] = s[t + ((i + 1) & 7)];
  }
}
