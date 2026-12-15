#include "fw_ctrl.h"

int32_t fw_clamp(int32_t v, int32_t lo, int32_t hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

int32_t fw_abs(int32_t v) {
    return v < 0 ? -v : v;
}

int32_t fw_lerp_q12(int32_t a, int32_t b, int32_t t_q12) {
    int32_t t = fw_clamp(t_q12, 0, 4096);
    int64_t diff = (int64_t)(b - a) * (int64_t)t;
    return a + (int32_t)(diff >> 12);
}

int32_t fw_slew_limit(int32_t current, int32_t target, int32_t max_step) {
    int32_t delta = target - current;
    if (delta > max_step) return current + max_step;
    if (delta < -max_step) return current - max_step;
    return target;
}
