#include "fw_ctrl.h"
#include <assert.h>
#include <stdio.h>

int main(void) {
    /* 1. PID closed-loop convergence check */
    pid_ctrl_t pid;
    pid_init(&pid, 2048, 256, 128, -200, 450);
    int32_t plant = 0;
    for (int step = 0; step < 80; ++step) {
        int32_t u = pid_step(&pid, 200, plant);
        plant += (u - plant) / 4;
    }
    assert(plant >= 190 && plant <= 210);

    /* 2. BMS fault shutdown safety invariant */
    bms_state_t bad_bms = { 2600, 3700, 300, 500, 0x01 };
    assert(bms_power_limit_kw(&bad_bms) == 0);

    /* 3. Thermal derate monotonic curve */
    thermal_state_t cool = { 700, 650, 250 };
    thermal_state_t warm = { 1050, 900, 250 };
    thermal_state_t hot  = { 1300, 1000, 250 };
    assert(thermal_derate_permille(&cool) == 1000);
    assert(thermal_derate_permille(&warm) == 500);
    assert(thermal_derate_permille(&hot) == 0);

    /* 4. End-to-end vehicle tick + CAN CRC-32 integrity + watchdog trip */
    kalman1d_t kf;
    kalman_init(&kf, 1000 << 4, 4096, 128, 256);
    watchdog_t wd;
    watchdog_init(&wd, 50u);
    watchdog_kick(&wd, 0u);
    bms_state_t ok_bms = { 3700, 3750, 310, 820, 0 };
    imu_sample_t imu = { 0, 0, 500 };
    can_frame_t frame;

    int32_t iq_ok = vehicle_control_tick(250, 0, 1500, 1500, &ok_bms, &cool, &imu, &wd, 20u, &pid, &kf, &frame);
    assert(iq_ok > 0);
    assert(can_verify_frame(&frame) == 1);

    /* Watchdog expiry forces zero torque */
    int32_t iq_fault = vehicle_control_tick(250, 0, 1500, 1500, &ok_bms, &cool, &imu, &wd, 200u, &pid, &kf, &frame);
    assert(iq_fault == 0);
    assert(wd.tripped == 1);
    assert(can_verify_frame(&frame) == 1);

    /* 5. Ring buffer overflow accounting */
    ringbuf_t rb;
    ringbuf_init(&rb);
    for (uint32_t i = 0; i < FW_RING_CAP + 4u; ++i) {
        ringbuf_push(&rb, i);
    }
    assert(rb.dropped == 5u);
    uint32_t first = 999u;
    assert(ringbuf_pop(&rb, &first) == 1 && first == 0u);

    printf("PASS pid=%d iq_ok=%d iq_fault=%d crc=0x%08x\n",
           plant, iq_ok, iq_fault, frame.crc);
    return 0;
}
