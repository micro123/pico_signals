#include "capture_scope.h"
#include <errno.h>

int capture_scope_init(struct capture_scope *scope, uint32_t samples, uint32_t percent,
		       uint32_t channel, bool rising, uint64_t wait_samples)
{
	uint32_t pre = ((samples * percent + 200) / 400) * 4;
	if (samples < 8 || samples > 65536 || samples % 4 ||
	    (percent != 10 && percent != 50) || !pre || pre >= samples || channel > 7 || !wait_samples) {
		return -EINVAL;
	}
	*scope = (struct capture_scope){.samples = samples, .pre = pre, .limit = pre + wait_samples,
		.mask = 1U << channel, .rising = rising};
	return 0;
}

int capture_scope_scan(struct capture_scope *scope, const uint8_t *raw, size_t count)
{
	for (size_t i = 0; i < count && !scope->triggered; i++, scope->position++) {
		bool value = (raw[i] & scope->mask) != 0;
		if (scope->position >= scope->limit) { return -ETIMEDOUT; }
		if (scope->position >= scope->pre && scope->have_previous &&
		    value == scope->rising && value != (bool)scope->previous) {
			scope->triggered = true;
			scope->trigger = scope->position;
		}
		scope->previous = value;
		scope->have_previous = true;
	}
	return 0;
}

static void reverse(uint8_t *raw, size_t begin, size_t end)
{
	while (begin < end && begin < --end) {
		uint8_t value = raw[begin]; raw[begin++] = raw[end]; raw[end] = value;
	}
}
void capture_rotate(uint8_t *raw, size_t size, size_t first)
{
	if (!first || first >= size) { return; }
	reverse(raw, 0, first); reverse(raw, first, size); reverse(raw, 0, size);
}
