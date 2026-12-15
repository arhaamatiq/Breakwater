#include "fw_ctrl.h"

int32_t imu_yaw_rate_filter(const imu_sample_t *s, int32_t prev_mdps) {
    /* First-order low-pass filter (alpha = 0.25 in Q12 = 1024) */
    return fw_lerp_q12(prev_mdps, s->gz_mdps, 1024);
}
