#ifndef SIGNALS_MODBUS_FRAME_H
#define SIGNALS_MODBUS_FRAME_H

#include <stddef.h>
#include <stdint.h>

uint16_t modbus_crc(const uint8_t *data, size_t size);
int modbus_data_check(const uint8_t *data, size_t size);
int modbus_frame(const uint8_t *data, size_t size, uint8_t packet[256]);
uint32_t modbus_silence_ms(uint32_t baud);

#endif
