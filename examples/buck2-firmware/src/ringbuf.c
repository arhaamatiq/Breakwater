#include "fw_ctrl.h"

void ringbuf_init(ringbuf_t *rb) {
    rb->head = 0;
    rb->tail = 0;
    rb->dropped = 0;
}

int ringbuf_push(ringbuf_t *rb, uint32_t v) {
    uint32_t next = (rb->head + 1u) % FW_RING_CAP;
    if (next == rb->tail) {
        rb->dropped++;
        return 0;
    }
    rb->buf[rb->head] = v;
    rb->head = next;
    return 1;
}

int ringbuf_pop(ringbuf_t *rb, uint32_t *out) {
    if (rb->head == rb->tail) {
        return 0;
    }
    *out = rb->buf[rb->tail];
    rb->tail = (rb->tail + 1u) % FW_RING_CAP;
    return 1;
}
