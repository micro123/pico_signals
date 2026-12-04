#include <errno.h>
#include <string.h>

#include "modbus_frame.h"

uint16_t modbus_crc(const uint8_t *data, size_t size)
{
	uint16_t crc = 0xffff;
	for (size_t i = 0; i < size; i++) {
		crc ^= data[i];
		for (unsigned int bit = 0; bit < 8; bit++) {
			crc = (crc >> 1) ^ ((crc & 1U) ? 0xa001 : 0);
		}
	}
	return crc;
}

int modbus_data_check(const uint8_t *data, size_t size)
{
	/* Raw RTU body: address + function + caller-supplied PDU, no CRC.
	 * Deliberate exception frames are allowed, reserved function zero is not.
	 */
	return size >= 2 && size <= 254 && data[0] <= 247 && data[1] != 0 ? 0 : -EINVAL;
}

int modbus_frame(const uint8_t *data, size_t size, uint8_t packet[256])
{
	int error = modbus_data_check(data, size);
	if (error != 0) {
		return error;
	}
	uint16_t crc = modbus_crc(data, size);
	memcpy(packet, data, size);
	packet[size] = crc;
	packet[size + 1] = crc >> 8;
	return (int)size + 2;
}

uint32_t modbus_silence_ms(uint32_t baud)
{
	/* >=3.5 11-bit characters; above 19200 baud the guide recommends 1.75 ms.
	 * Round upward to MCU milliseconds and enforce before and after TX.
	 */
	return baud > 19200 ? 2 : (38500U + baud - 1) / baud;
}
