#include "fw_ctrl.h"

extern uint32_t _estack;

void Reset_Handler(void);
void Default_Handler(void);

__attribute__((section(".isr_vector"), used))
const void *g_pfnVectors[] = {
    &_estack,
    Reset_Handler,
    Default_Handler,
    Default_Handler,
};

volatile int32_t g_last_iq = 0;
volatile uint32_t g_last_crc = 0;

void Default_Handler(void) {
    for (;;) {
    }
}

void Reset_Handler(void) {
    pid_ctrl_t pid;
    kalman1d_t kf;
    watchdog_t wd;
    can_frame_t frame;
    ringbuf_t log_rb;

    pid_init(&pid, 4096, 128, 64, -180, 450);
    kalman_init(&kf, 0, 4096, 256, 512);
    watchdog_init(&wd, 50u);
    ringbuf_init(&log_rb);

    bms_state_t bms = { 3650, 3720, 320, 780, 0 };
    thermal_state_t th = { 650, 580, 250 };
    imu_sample_t imu = { 0, 0, 1200 };

    for (uint32_t tick = 0; tick < 16u; ++tick) {
        watchdog_kick(&wd, tick * 10u);
        int32_t iq = vehicle_control_tick(
            220, 0, 1200 + (int32_t)tick * 10, 1200 + (int32_t)tick * 10,
            &bms, &th, &imu, &wd, tick * 10u, &pid, &kf, &frame);
        uint32_t faults = fault_code_pack(bms.fault_flags, wd.tripped, thermal_derate_permille(&th));
        uint32_t csum = telemetry_checksum(iq, 1200, VEH_DRIVE, faults);
        ringbuf_push(&log_rb, csum);
        g_last_iq = iq;
        g_last_crc = frame.crc;
    }

    for (;;) {
    }
}
