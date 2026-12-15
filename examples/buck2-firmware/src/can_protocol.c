#include "fw_ctrl.h"

int can_encode_torque(can_frame_t *f, uint32_t id, int32_t torque_nm, vehicle_mode_t mode) {
    f->id = id & 0x7FFu;
    f->dlc = 8u;
    uint32_t t = (uint32_t)torque_nm;
    f->data[0] = (uint8_t)(t & 0xFFu);
    f->data[1] = (uint8_t)((t >> 8) & 0xFFu);
    f->data[2] = (uint8_t)((t >> 16) & 0xFFu);
    f->data[3] = (uint8_t)((t >> 24) & 0xFFu);
    f->data[4] = (uint8_t)mode;
    f->data[5] = FW_VERSION_MAJOR;
    f->data[6] = FW_VERSION_MINOR;
    f->data[7] = (uint8_t)(f->data[0] ^ f->data[4] ^ 0xA5u);
    f->crc = crc32_compute(f->data, f->dlc);
    return 0;
}

int can_verify_frame(const can_frame_t *f) {
    if (f->dlc > FW_CAN_MAX_DLC) return 0;
    return crc32_compute(f->data, f->dlc) == f->crc;
}
