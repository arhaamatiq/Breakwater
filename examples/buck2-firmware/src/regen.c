#include "fw_ctrl.h"

int32_t regen_blend_nm(int32_t brake_pct, int32_t soc_permille, int32_t speed_rpm) {
    if (brake_pct <= 0 || speed_rpm < 150 || soc_permille >= 960) {
        return 0;
    }
    int32_t base = (fw_clamp(brake_pct, 0, 100) * 160) / 100;
    if (soc_permille > 880) {
        base = (base * (960 - soc_permille)) / 80;
    }
    return fw_clamp(base, 0, 160);
}
