#include "fw_ctrl.h"

int32_t foc_iq_command(int32_t torque_nm, int32_t flux_q12) {
    int32_t f = flux_q12 > 256 ? flux_q12 : 256;
    int64_t iq = ((int64_t)torque_nm << 12) / f;
    return fw_clamp((int32_t)iq, -600, 600);
}
