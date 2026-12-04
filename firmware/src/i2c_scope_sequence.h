#ifndef SIGNALS_I2C_SCOPE_SEQUENCE_H
#define SIGNALS_I2C_SCOPE_SEQUENCE_H

#include <stddef.h>
#include <stdint.h>

#define I2C_SCOPE_CLOCK_HZ 4000000U
#define I2C_SCOPE_COMMAND_MAX 64
#define I2C_SCOPE_COMMAND_CYCLES 5U

/* Low 16 bits: PIO instruction. High 16 bits: delay-loop count.
 * The four-instruction engine adds five execution cycles per command.
 */
int i2c_scope_build(uint8_t address, uint32_t hz, uint32_t words[I2C_SCOPE_COMMAND_MAX]);
int i2c_scope_result(uint8_t address, uint32_t sampled);

#endif
