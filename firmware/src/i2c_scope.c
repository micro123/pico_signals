#include <errno.h>

#include <zephyr/device.h>
#include <zephyr/drivers/clock_control.h>
#include <zephyr/drivers/dma.h>
#include <zephyr/drivers/misc/pio_rpi_pico/pio_rpi_pico.h>
#include <zephyr/dt-bindings/dma/rpi-pico-dma-rp2350.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>
#include <hardware/gpio.h>

#include "i2c_scope.h"
#include "i2c_scope_sequence.h"

static const struct device *const pio_device = DEVICE_DT_GET(DT_ALIAS(signals_pio));
static const struct device *const dma_device = DEVICE_DT_GET(DT_NODELABEL(dma));
static const struct device *const clock_device = DEVICE_DT_GET(DT_CLOCKS_CTLR(DT_ALIAS(signals_pio)));
static PIO pio;
static int state_machine = -1;
static int dma_channel = -1;
static uint32_t program_offset;
static uint32_t words[I2C_SCOPE_COMMAND_MAX];
static atomic_t dma_error;

/* Assembled from i2c_scope.pio. OUT EXEC consumes one extra execution cycle. */
RPI_PICO_PIO_DEFINE_PROGRAM(scope_engine, 0, 3,
	0x80a0, /* pull block */
	0x60f0, /* out exec, 16 */
	0x6050, /* out y, 16 */
	0x0083  /* jmp y--, 3 */
);

static void dma_complete(const struct device *dev, void *user, uint32_t channel, int status)
{
	ARG_UNUSED(dev);
	ARG_UNUSED(user);
	ARG_UNUSED(channel);
	if (status < 0) {
		atomic_set(&dma_error, status);
	}
}

static int stop_transfer(void)
{
	pio_sm_set_enabled(pio, state_machine, false);
	int error = dma_stop(dma_device, dma_channel);
	struct dma_status status;

	/* The RP driver aborts asynchronously. Do not reuse the command buffer
	 * or release its channel until the abort has reached hardware.
	 */
	for (unsigned int waited = 0; error == 0; waited++) {
		error = dma_get_status(dma_device, dma_channel, &status);
		if (error != 0 || !status.busy) {
			break;
		}
		if (waited == 1000) {
			error = -ETIMEDOUT;
			break;
		}
		k_busy_wait(1);
	}
	/* Restart clears a stalled injected WAIT before forcing idle. */
	pio_sm_restart(pio, state_machine);
	pio_sm_exec(pio, state_machine, pio_encode_set(pio_pins, 0));
	pio_sm_exec(pio, state_machine, pio_encode_set(pio_pindirs, 4));
	pio_sm_clear_fifos(pio, state_machine);
	return error;
}

int i2c_scope_release(void)
{
	if (state_machine < 0) {
		return 0;
	}
	int error = stop_transfer();

	if (error != 0) {
		return error;
	}
	dma_release_channel(dma_device, dma_channel);
	dma_channel = -1;
	pio_remove_program(pio, RPI_PICO_PIO_GET_PROGRAM(scope_engine), program_offset);
	pio_sm_unclaim(pio, state_machine);
	state_machine = -1;
	return 0;
}

int i2c_scope_prepare(bool pullups)
{
	if (!device_is_ready(pio_device) || !device_is_ready(dma_device)) {
		return -ENODEV;
	}
	pio = pio_rpi_pico_get_pio(pio_device);
	if (state_machine < 0) {
		size_t allocated;
		int error = pio_rpi_pico_allocate_sm(pio_device, &allocated);

		if (error != 0) {
			return error;
		}
		if (!pio_can_add_program(pio, RPI_PICO_PIO_GET_PROGRAM(scope_engine))) {
			pio_sm_unclaim(pio, allocated);
			return -ENOSPC;
		}
		dma_channel = dma_request_channel(dma_device, NULL);
		if (dma_channel < 0) {
			pio_sm_unclaim(pio, allocated);
			return dma_channel;
		}
		state_machine = allocated;
		program_offset = pio_add_program(pio, RPI_PICO_PIO_GET_PROGRAM(scope_engine));
	}
	uint32_t clock_hz;
	int error = clock_control_get_rate(clock_device,
		(clock_control_subsys_t)DT_CLOCKS_CELL(DT_ALIAS(signals_pio), clk_id), &clock_hz);

	if (error != 0) {
		i2c_scope_release();
		return error;
	}
	pio_sm_config config = pio_get_default_sm_config();

	sm_config_set_set_pins(&config, 0, 3);
	sm_config_set_in_pins(&config, 0);
	sm_config_set_out_shift(&config, true, false, 32);
	sm_config_set_in_shift(&config, false, false, 32);
	sm_config_set_wrap(&config, program_offset + scope_engine_wrap_target,
			   program_offset + scope_engine_wrap);
	sm_config_set_clkdiv(&config, (float)clock_hz / I2C_SCOPE_CLOCK_HZ);
	pio_sm_init(pio, state_machine, program_offset, &config);
	pio_sm_set_pins_with_mask(pio, state_machine, 0, 7);
	pio_sm_set_pindirs_with_mask(pio, state_machine, 4, 7);
	for (unsigned int pin = 0; pin < 3; pin++) {
		gpio_set_input_enabled(pin, true);
		gpio_set_pulls(pin, pin < 2 && pullups, false);
		pio_gpio_init(pio, pin);
	}
	return 0;
}

int i2c_scope_address(uint8_t address, uint32_t hz)
{
	if (state_machine < 0) {
		return -EACCES;
	}
	if (!gpio_get(0)) {
		return -EBUSY;
	}
	int count = i2c_scope_build(address, hz, words);

	if (count < 0) {
		return count;
	}
	struct dma_block_config block = {
		.source_address = (uintptr_t)words,
		.dest_address = (uintptr_t)&pio->txf[state_machine],
		.block_size = count * sizeof(words[0]),
		.source_addr_adj = DMA_ADDR_ADJ_INCREMENT,
		.dest_addr_adj = DMA_ADDR_ADJ_NO_CHANGE,
	};
	struct dma_config transfer = {
		.channel_direction = MEMORY_TO_PERIPHERAL,
		.source_data_size = 4,
		.dest_data_size = 4,
		.source_burst_length = 1,
		.dest_burst_length = 1,
		.block_count = 1,
		.head_block = &block,
		.dma_slot = RPI_PICO_DMA_DREQ_TO_SLOT(pio_get_dreq(pio, state_machine, true)),
		.dma_callback = dma_complete,
	};

	pio_sm_restart(pio, state_machine);
	pio_sm_clear_fifos(pio, state_machine);
	pio_sm_exec(pio, state_machine, pio_encode_jmp(program_offset));
	atomic_set(&dma_error, 0);
	int error = dma_config(dma_device, dma_channel, &transfer);

	if (error == 0) {
		error = dma_start(dma_device, dma_channel);
	}
	if (error == 0) {
		pio_sm_set_enabled(pio, state_machine, true);
		int64_t deadline = k_uptime_get() + 20;

		while (pio_sm_is_rx_fifo_empty(pio, state_machine)) {
			error = atomic_get(&dma_error);
			if (error != 0 || k_uptime_get() >= deadline) {
				error = error != 0 ? error : -ETIMEDOUT;
				break;
			}
			k_sleep(K_MSEC(1));
		}
		if (error == 0) {
			error = i2c_scope_result(address, pio_sm_get(pio, state_machine));
		}
	}
	int stop_error = stop_transfer();

	return stop_error != 0 ? stop_error : error;
}

int i2c_scope_state_machine(void) { return state_machine; }
int i2c_scope_dma_channel(void) { return dma_channel; }
