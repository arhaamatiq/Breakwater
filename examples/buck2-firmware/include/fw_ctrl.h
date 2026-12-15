#ifndef FW_CTRL_H
#define FW_CTRL_H

#include <stdint.h>
#include <stddef.h>

#define FW_VERSION_MAJOR 1u
#define FW_VERSION_MINOR 4u
#define FW_CAN_MAX_DLC   8u
#define FW_RING_CAP      32u

typedef struct {
    int32_t kp_q12;
    int32_t ki_q12;
    int32_t kd_q12;
    int32_t integral;
    int32_t prev_err;
    int32_t out_min;
    int32_t out_max;
} pid_ctrl_t;

typedef struct {
    uint32_t id;
    uint8_t  dlc;
    uint8_t  data[FW_CAN_MAX_DLC];
    uint32_t crc;
} can_frame_t;

typedef struct {
    int32_t x_q12;
    int32_t p_q12;
    int32_t q_q12;
    int32_t r_q12;
} kalman1d_t;

typedef struct {
    int32_t cell_mv_min;
    int32_t cell_mv_max;
    int32_t pack_temp_c10;
    int32_t soc_permille;
    uint32_t fault_flags;
} bms_state_t;

typedef struct {
    int32_t motor_temp_c10;
    int32_t inverter_temp_c10;
    int32_t ambient_temp_c10;
} thermal_state_t;

typedef struct {
    int32_t ax_mg;
    int32_t ay_mg;
    int32_t gz_mdps;
} imu_sample_t;

typedef struct {
    uint32_t last_kick_ms;
    uint32_t timeout_ms;
    uint8_t  tripped;
} watchdog_t;

typedef struct {
    uint32_t buf[FW_RING_CAP];
    uint32_t head;
    uint32_t tail;
    uint32_t dropped;
} ringbuf_t;

typedef enum {
    VEH_INIT = 0,
    VEH_STANDBY = 1,
    VEH_DRIVE = 2,
    VEH_DERATE = 3,
    VEH_FAULT = 4
} vehicle_mode_t;

/* Core control & safety modules */
int32_t fw_clamp(int32_t v, int32_t lo, int32_t hi);
int32_t fw_abs(int32_t v);
int32_t fw_lerp_q12(int32_t a, int32_t b, int32_t t_q12);
int32_t fw_slew_limit(int32_t current, int32_t target, int32_t max_step);
uint32_t crc32_compute(const uint8_t *data, size_t len);
void pid_init(pid_ctrl_t *p, int32_t kp, int32_t ki, int32_t kd, int32_t lo, int32_t hi);
int32_t pid_step(pid_ctrl_t *p, int32_t setpoint, int32_t measured);
void kalman_init(kalman1d_t *k, int32_t x0, int32_t p0, int32_t q, int32_t r);
int32_t kalman_update(kalman1d_t *k, int32_t z_q12);
int32_t bms_power_limit_kw(const bms_state_t *b);
int32_t thermal_derate_permille(const thermal_state_t *th);
int32_t torque_arbitrate(int32_t pedal_nm, int32_t regen_nm, int32_t bms_kw, int32_t thermal_pm, int32_t speed_rpm);
int32_t foc_iq_command(int32_t torque_nm, int32_t flux_q12);
int32_t imu_yaw_rate_filter(const imu_sample_t *s, int32_t prev_mdps);
int can_encode_torque(can_frame_t *f, uint32_t id, int32_t torque_nm, vehicle_mode_t mode);
int can_verify_frame(const can_frame_t *f);
void watchdog_init(watchdog_t *w, uint32_t timeout_ms);
void watchdog_kick(watchdog_t *w, uint32_t now_ms);
int watchdog_check(watchdog_t *w, uint32_t now_ms);
void ringbuf_init(ringbuf_t *rb);
int ringbuf_push(ringbuf_t *rb, uint32_t v);
int ringbuf_pop(ringbuf_t *rb, uint32_t *out);
vehicle_mode_t veh_state_step(vehicle_mode_t cur, const bms_state_t *bms, const thermal_state_t *th, const watchdog_t *wd);
uint32_t fault_code_pack(uint32_t bms_flags, uint8_t wd_trip, int32_t thermal_pm);
uint32_t telemetry_checksum(int32_t torque_nm, int32_t speed_rpm, vehicle_mode_t mode, uint32_t faults);
int32_t regen_blend_nm(int32_t brake_pct, int32_t soc_permille, int32_t speed_rpm);
int32_t slip_ratio_permille(int32_t wheel_rpm, int32_t ref_rpm);
int32_t traction_limit_nm(int32_t req_nm, int32_t slip_pm);
int32_t vehicle_control_tick(int32_t pedal_nm, int32_t brake_pct, int32_t wheel_rpm, int32_t ref_rpm,
                             const bms_state_t *bms, const thermal_state_t *th,
                             const imu_sample_t *imu, watchdog_t *wd, uint32_t now_ms,
                             pid_ctrl_t *pid, kalman1d_t *kf, can_frame_t *out_frame);

#endif
