#include "fw_ctrl.h"

int32_t slip_ratio_permille(int32_t wheel_rpm, int32_t ref_rpm) {
    int32_t denom = ref_rpm > 50 ? ref_rpm : 50;
    int32_t diff = wheel_rpm - ref_rpm;
    return fw_clamp((diff * 1000) / denom, -1000, 1000);
}

int32_t traction_limit_nm(int32_t req_nm, int32_t slip_pm) {
    if (req_nm <= 0 || slip_pm <= 80) {
        return req_nm;
    }
    int32_t excess = fw_clamp(slip_pm - 80, 0, 400);
    return (req_nm * (400 - excess)) / 400;
}
