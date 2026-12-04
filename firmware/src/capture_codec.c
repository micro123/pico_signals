#include "capture_codec.h"
#include <string.h>

size_t capture_pack(const uint8_t *raw, size_t size, uint8_t *dest, bool *rle)
{
	size_t output = 0;
	for (size_t start = 0; start < size;) {
		size_t end = start + 1;
		while (end < size && raw[end] == raw[start] && end - start < 65535) {
			end++;
		}
		if (output + 3 >= size) {
			memcpy(dest, raw, size);
			*rle = false;
			return size;
		}
		uint16_t count = end - start;
		dest[output++] = raw[start];
		dest[output++] = count & 255;
		dest[output++] = count >> 8;
		start = end;
	}
	*rle = true;
	return output;
}
