#ifndef SIGNALS_CAPTURE_RING_H
#define SIGNALS_CAPTURE_RING_H
#include <stdint.h>

#define CAPTURE_BLOCK 2048U
#define CAPTURE_SLOTS 64U
#define CAPTURE_RING_BYTES (CAPTURE_BLOCK * CAPTURE_SLOTS)
/* Two slots belong to chained DMA channels. Reserving a slot for reuse moves
 * the read cursor past overwritten blocks; DMA never waits for the consumer.
 * Callers serialize access, including copying a block before releasing the lock. */
struct capture_ring {
	uint32_t produced, consumed, armed, overwritten;
};
void capture_ring_init(struct capture_ring *ring);
int capture_ring_complete(struct capture_ring *ring, uint32_t sequence, uint32_t *next);
int capture_ring_ack(struct capture_ring *ring, uint32_t next);
#endif
