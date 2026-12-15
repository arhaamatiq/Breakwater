#include "fw_ctrl.h"

uint32_t fault_code_pack(uint32_t bms_flags, uint8_t wd_trip, int32_t thermal_pm) {
    uint32_t code = (bms_flags & 0xFFFFu);
    if (wd_trip) code |= (1u << 16);
    if (thermal_pm < 800) code |= (1u << 17);
    if (thermal_pm == 0) code |= (1u << 18);
    return code;
}
