#ifndef SIGNALS_CAPTURE_CODEC_H
#define SIGNALS_CAPTURE_CODEC_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
/* RLE8: value:u8, count:u16 little endian; count 1..65535.
 * Select raw when RLE is not strictly smaller. Destination capacity >= size.
 */
size_t capture_pack(const uint8_t *raw, size_t size, uint8_t *dest, bool *rle);
#endif
