#ifndef SIGNALS_CAPTURE_SCOPE_H
#define SIGNALS_CAPTURE_SCOPE_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
struct capture_scope {
	uint32_t samples, pre, next;
	uint64_t position, limit, trigger;
	uint8_t mask, previous;
	bool rising, have_previous, triggered;
};
int capture_scope_init(struct capture_scope *scope, uint32_t samples, uint32_t percent,
		       uint32_t channel, bool rising, uint64_t wait_samples);
int capture_scope_scan(struct capture_scope *scope, const uint8_t *raw, size_t count);
void capture_rotate(uint8_t *raw, size_t size, size_t first);
#endif
