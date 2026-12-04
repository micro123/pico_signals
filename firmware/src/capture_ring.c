#include "capture_ring.h"
#include <errno.h>

void capture_ring_init(struct capture_ring *ring)
{
	*ring = (struct capture_ring){.armed = 2};
}

int capture_ring_complete(struct capture_ring *ring, uint32_t sequence, uint32_t *next)
{
	if (sequence != ring->produced || ring->armed == UINT32_MAX) { return -EIO; }
	ring->produced++;
	if (ring->armed - ring->consumed == CAPTURE_SLOTS) {
		ring->consumed++;
		ring->overwritten++;
	}
	*next = ring->armed++;
	return 0;
}

int capture_ring_ack(struct capture_ring *ring, uint32_t next)
{
	/* A delayed ACK can refer to a block which has already been overwritten. */
	if (next <= ring->consumed) { return 0; }
	if (next != ring->consumed + 1 || next > ring->produced) { return -EINVAL; }
	ring->consumed = next;
	return 0;
}
