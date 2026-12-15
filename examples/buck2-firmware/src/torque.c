#include "fw_ctrl.h"

int32_t torque_arbitrate(int32_t pedal_nm, int32_t regen_nm, int32_t bms_kw,
                         int32_t thermal_pm, int32_t speed_rpm) {
    int32_t req = pedal_nm - regen_nm;
    int32_t max_nm = 450;
    if (bms_kw <= 0 || thermal_pm <= 0) {
        return req < 0 ? fw_clamp(req, -50, 0) : 0;
    }
    if (speed_rpm > 500) {
        int32_t power_cap = (bms_kw * 9549) / speed_rpm;
        if (power_cap < max_nm) max_nm = power_cap;
    }
    max_nm = (max_nm * fw_clamp(thermal_pm, 0, 1000)) / 1000;
    return fw_clamp(req, -180, max_nm);
}
