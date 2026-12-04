#ifndef SIGNALS_I2C_SCOPE_H
#define SIGNALS_I2C_SCOPE_H

#include <stdbool.h>
#include <stdint.h>

int i2c_scope_prepare(bool pullups);
int i2c_scope_release(void);
/* PIO1 + DMA, address only. Returns 0 on ACK, -ENXIO on NACK or another
 * errno on bus/DMA failure. hz is the requested SCL rate, 2000..20000.
 */
int i2c_scope_address(uint8_t address, uint32_t hz);
int i2c_scope_state_machine(void);
int i2c_scope_dma_channel(void);

#endif
