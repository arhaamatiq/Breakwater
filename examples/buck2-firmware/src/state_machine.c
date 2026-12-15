#include "fw_ctrl.h"

vehicle_mode_t veh_state_step(vehicle_mode_t cur, const bms_state_t *bms,
                              const thermal_state_t *th, const watchdog_t *wd) {
    if (wd->tripped || bms->fault_flags != 0 || bms_power_limit_kw(bms) == 0) {
        return VEH_FAULT;
    }
    int32_t pm = thermal_derate_permille(th);
    if (pm == 0) {
        return VEH_FAULT;
    }
    if (pm < 800) {
        return VEH_DERATE;
    }
    if (cur == VEH_INIT) {
        return VEH_STANDBY;
    }
    return VEH_DRIVE;
}
