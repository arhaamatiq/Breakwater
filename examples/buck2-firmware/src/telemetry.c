#include "fw_ctrl.h"

uint32_t telemetry_checksum(int32_t torque_nm, int32_t speed_rpm,
                            vehicle_mode_t mode, uint32_t faults) {
    uint8_t buf[16];
    uint32_t vals[4] = {
        (uint32_t)torque_nm,
        (uint32_t)speed_rpm,
        (uint32_t)mode,
        faults,
    };
    for (int i = 0; i < 4; ++i) {
        buf[i * 4 + 0] = (uint8_t)(vals[i] & 0xFFu);
        buf[i * 4 + 1] = (uint8_t)((vals[i] >> 8) & 0xFFu);
        buf[i * 4 + 2] = (uint8_t)((vals[i] >> 16) & 0xFFu);
        buf[i * 4 + 3] = (uint8_t)((vals[i] >> 24) & 0xFFu);
    }
    return crc32_compute(buf, sizeof(buf));
}
