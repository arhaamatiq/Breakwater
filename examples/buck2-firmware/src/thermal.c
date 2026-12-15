#include "fw_ctrl.h"

int32_t thermal_derate_permille(const thermal_state_t *th) {
    int32_t hottest = th->motor_temp_c10 > th->inverter_temp_c10
                    ? th->motor_temp_c10
                    : th->inverter_temp_c10;
    if (hottest <= 850) return 1000;
    if (hottest >= 1250) return 0;
    return ((1250 - hottest) * 1000) / 400;
}
