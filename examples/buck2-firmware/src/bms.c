#include "fw_ctrl.h"

int32_t bms_power_limit_kw(const bms_state_t *b) {
    if (b->fault_flags != 0 || b->cell_mv_min < 2800 || b->cell_mv_max > 4250) {
        return 0;
    }
    int32_t limit = 250;
    if (b->soc_permille < 150) {
        limit = (limit * fw_clamp(b->soc_permille, 20, 150)) / 150;
    }
    if (b->pack_temp_c10 > 500) {
        int32_t over = fw_clamp(b->pack_temp_c10 - 500, 0, 150);
        limit = (limit * (150 - over)) / 150;
    }
    return fw_clamp(limit, 0, 250);
}
