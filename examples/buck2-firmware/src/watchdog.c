#include "fw_ctrl.h"

void watchdog_init(watchdog_t *w, uint32_t timeout_ms) {
    w->last_kick_ms = 0;
    w->timeout_ms = timeout_ms;
    w->tripped = 0;
}

void watchdog_kick(watchdog_t *w, uint32_t now_ms) {
    if (!w->tripped) {
        w->last_kick_ms = now_ms;
    }
}

int watchdog_check(watchdog_t *w, uint32_t now_ms) {
    if ((now_ms - w->last_kick_ms) > w->timeout_ms) {
        w->tripped = 1;
    }
    return w->tripped;
}
