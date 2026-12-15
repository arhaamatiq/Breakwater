#include "fw_ctrl.h"

int32_t vehicle_control_tick(int32_t pedal_nm, int32_t brake_pct, int32_t wheel_rpm, int32_t ref_rpm,
                             const bms_state_t *bms, const thermal_state_t *th,
                             const imu_sample_t *imu, watchdog_t *wd, uint32_t now_ms,
                             pid_ctrl_t *pid, kalman1d_t *kf, can_frame_t *out_frame) {
    watchdog_check(wd, now_ms);
    vehicle_mode_t mode = veh_state_step(VEH_DRIVE, bms, th, wd);
    int32_t bms_kw = bms_power_limit_kw(bms);
    int32_t th_pm = thermal_derate_permille(th);
    int32_t regen = regen_blend_nm(brake_pct, bms->soc_permille, ref_rpm);
    int32_t est_rpm = kalman_update(kf, ref_rpm << 4) >> 4;
    int32_t arb_nm = torque_arbitrate(pedal_nm, regen, bms_kw, th_pm, est_rpm);
    int32_t slip = slip_ratio_permille(wheel_rpm, est_rpm);
    int32_t safe_nm = traction_limit_nm(arb_nm, slip);
    int32_t yaw = imu_yaw_rate_filter(imu, 0);
    if (fw_abs(yaw) > 45000) {
        safe_nm = (safe_nm * 700) / 1000;
    }
    int32_t cmd_nm = (mode == VEH_FAULT) ? 0 : pid_step(pid, safe_nm, 0);
    int32_t iq = foc_iq_command(cmd_nm, 4096);
    can_encode_torque(out_frame, 0x118u, iq, mode);
    return iq;
}
