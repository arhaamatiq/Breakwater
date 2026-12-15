#include "fw_ctrl.h"

void kalman_init(kalman1d_t *k, int32_t x0, int32_t p0, int32_t q, int32_t r) {
    k->x_q12 = x0;
    k->p_q12 = p0;
    k->q_q12 = q;
    k->r_q12 = r;
}

int32_t kalman_update(kalman1d_t *k, int32_t z_q12) {
    int32_t p_pred = k->p_q12 + k->q_q12;
    int32_t denom = p_pred + k->r_q12;
    if (denom <= 0) denom = 1;
    int32_t gain_q12 = (int32_t)(((int64_t)p_pred << 12) / denom);
    int32_t innov = z_q12 - k->x_q12;
    k->x_q12 += (int32_t)(((int64_t)gain_q12 * innov) >> 12);
    k->p_q12 = (int32_t)(((int64_t)(4096 - gain_q12) * p_pred) >> 12);
    return k->x_q12;
}
