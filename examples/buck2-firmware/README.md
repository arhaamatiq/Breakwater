# Buck2 embedded firmware + host simulation example

A self-contained Buck2 project that cross-compiles a 19-module freestanding ARM
Cortex-M4 vehicle control firmware (`//:vehicle_ctrl`) and builds and executes a
host closed-loop control simulation test (`//:sim_verify`), totaling 42 build,
link, and verification actions.

## Prerequisites

- `buck2`
- `arm-none-eabi-gcc` and `arm-none-eabi-objcopy` (e.g. `gcc-arm-none-eabi` on Linux)
- `gcc` (host C compiler for the closed-loop simulation test)
- `breakwater-exec` built from `rust/`

## Running against `breakwater-exec`

Start the REAPI v2 server:

```bash
breakwater exec serve --listen 127.0.0.1:8980 --workers 8 --staging overlay
```

Build and verify remotely with Buck2:

```bash
cd examples/buck2-firmware

# Cold remote build (42 remote actions)
buck2 build --remote-only //:vehicle_ctrl //:sim_verify

# Warm remote cache check (42 Action Cache hits)
buck2 clean
buck2 build --remote-only //:vehicle_ctrl //:sim_verify
```

To verify output parity against a local build:

```bash
buck2 build --local-only --show-full-output //:vehicle_ctrl
buck2 build --remote-only --show-full-output //:vehicle_ctrl
```

Both produce byte-identical `vehicle_ctrl.bin` outputs. Editing a single source
module (`src/pid.c`) rebuilds 2 actions (compile + link); editing the shared
header (`include/fw_ctrl.h`) invalidates and rebuilds all 42 actions.
