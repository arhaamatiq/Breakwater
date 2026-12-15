#include "fw_ctrl.h"

void pid_init(pid_ctrl_t *p, int32_t kp, int32_t ki, int32_t kd, int32_t lo, int32_t hi) {
    p->kp_q12 = kp;
    p->ki_q12 = ki;
    p->kd_q12 = kd;
    p->integral = 0;
    p->prev_err = 0;
    p->out_min = lo;
    p->out_max = hi;
}

int32_t pid_step(pid_ctrl_t *p, int32_t setpoint, int32_t measured) {
    int32_t err = setpoint - measured;
    p->integral = fw_clamp(p->integral + err, -200000, 200000);
    int32_t deriv = err - p->prev_err;
    p->prev_err = err;
    int64_t acc = ((int64_t)p->kp_q12 * err)
                + ((int64_t)p->ki_q12 * p->integral)
                + ((int64_t)p->kd_q12 * deriv);
    return fw_clamp((int32_t)(acc >> 12), p->out_min, p->out_max);
}
