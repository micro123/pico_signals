#include <errno.h>

#include <zephyr/device.h>
#include <zephyr/drivers/clock_control.h>
#include <zephyr/drivers/dma.h>
#include <zephyr/drivers/misc/pio_rpi_pico/pio_rpi_pico.h>
#include <zephyr/dt-bindings/dma/rpi-pico-dma-rp2350.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>
#include <hardware/gpio.h>

#include "serial_pio.h"
#include "serial_pio_program.h"

static const struct device *const pio_device = DEVICE_DT_GET(DT_ALIAS(signals_pio));
static const struct device *const dma_device = DEVICE_DT_GET(DT_NODELABEL(dma));
static const struct device *const clock_device = DEVICE_DT_GET(DT_CLOCKS_CTLR(DT_ALIAS(signals_pio)));
static PIO pio;
static int sm = -1;
static int tx_dma = -1;
static int rx_dma = -1;
static uint32_t offset;
static bool is_spi;
static uint32_t rate;
static unsigned int uart_bits, uart_stop, spi_mode;
static char uart_parity;
static uint16_t instructions[SERIAL_PIO_PROGRAM_MAX];
static struct pio_program program = {.instructions = instructions, .origin = -1};
static uint32_t tx_words[SERIAL_PIO_MAX_BYTES];
static uint32_t rx_words[SERIAL_PIO_MAX_BYTES];
static atomic_t completed;
static atomic_t dma_error;

static void dma_complete(const struct device *dev, void *user, uint32_t channel, int status)
{
	ARG_UNUSED(dev);
	ARG_UNUSED(user);
	if (status < 0) {
		atomic_set(&dma_error, status);
	}
	atomic_or(&completed, channel == (uint32_t)tx_dma ? 1 : 2);
}

static int abort_dma(int channel)
{
	if (channel < 0) {
		return 0;
	}
	int error = dma_stop(dma_device, channel);
	struct dma_status status;

	for (unsigned int waited = 0; error == 0; waited++) {
		error = dma_get_status(dma_device, channel, &status);
		if (error != 0 || !status.busy) {
			break;
		}
		if (waited == 1000) {
			return -ETIMEDOUT;
		}
		k_busy_wait(1);
	}
	return error;
}

static int idle(void)
{
	pio_sm_set_enabled(pio, sm, false);
	int tx_error = abort_dma(tx_dma);
	int rx_error = abort_dma(rx_dma);

	pio_sm_restart(pio, sm);
	pio_interrupt_clear(pio, sm);
	/* Injected instructions have no optional sideset; restore all idle pins
	 * with SDK helpers, which temporarily configure SET's mapping.
	 */
	uint32_t mask = is_spi ? 14U : 1U;
	uint32_t values = is_spi ? 2U | ((spi_mode & 2) ? 4U : 0U) : 1U;

	pio_sm_set_pins_with_mask(pio, sm, values, mask);
	pio_sm_clear_fifos(pio, sm);
	return tx_error != 0 ? tx_error : rx_error;
}

int serial_pio_release(void)
{
	if (sm < 0) {
		return 0;
	}
	int error = idle();

	if (error != 0) {
		return error;
	}
	/* Drop output enables before returning pin ownership. */
	pio_sm_set_pindirs_with_mask(pio, sm, 0, is_spi ? 15U : 1U);
	dma_release_channel(dma_device, tx_dma);
	if (rx_dma >= 0) {
		dma_release_channel(dma_device, rx_dma);
	}
	pio_remove_program(pio, &program, offset);
	pio_sm_unclaim(pio, sm);
	sm = tx_dma = rx_dma = -1;
	return 0;
}

static int configure(bool spi, uint32_t requested, unsigned int bits, char parity,
		     unsigned int stop, unsigned int mode)
{
	int error = serial_pio_release();

	if (error != 0) {
		return error;
	}
	if (!device_is_ready(pio_device) || !device_is_ready(dma_device)) {
		return -ENODEV;
	}
	pio = pio_rpi_pico_get_pio(pio_device);
	size_t allocated;

	error = pio_rpi_pico_allocate_sm(pio_device, &allocated);
	if (error != 0) {
		return error;
	}
	int length = spi ? serial_pio_spi_program(mode, allocated, instructions) :
		serial_pio_uart_program(bits, parity, stop, allocated, instructions);

	if (length < 0) {
		pio_sm_unclaim(pio, allocated);
		return length;
	}
	program.length = length;
	if (!pio_can_add_program(pio, &program)) {
		pio_sm_unclaim(pio, allocated);
		return -ENOSPC;
	}
	tx_dma = dma_request_channel(dma_device, NULL);
	if (tx_dma < 0) {
		pio_sm_unclaim(pio, allocated);
		return tx_dma;
	}
	rx_dma = spi ? dma_request_channel(dma_device, NULL) : -1;
	if (spi && rx_dma < 0) {
		dma_release_channel(dma_device, tx_dma);
		tx_dma = -1;
		pio_sm_unclaim(pio, allocated);
		return rx_dma;
	}
	sm = allocated;
	is_spi = spi;
	spi_mode = mode;
	rate = requested;
	uart_bits = bits;
	uart_parity = parity;
	uart_stop = stop;
	offset = pio_add_program(pio, &program);
	uint32_t clock_hz;

	error = clock_control_get_rate(clock_device,
		(clock_control_subsys_t)DT_CLOCKS_CELL(DT_ALIAS(signals_pio), clk_id), &clock_hz);
	if (error != 0) {
		serial_pio_release();
		return error;
	}
	pio_sm_config config = pio_get_default_sm_config();

	sm_config_set_out_pins(&config, spi ? 3 : 0, 1);
	sm_config_set_out_shift(&config, !spi, spi, spi ? 8 : 32);
	sm_config_set_wrap(&config, offset, offset + length - 1);
	if (spi) {
		sm_config_set_set_pins(&config, 1, 1);
		sm_config_set_sideset(&config, 1, false, false);
		sm_config_set_sideset_pins(&config, 2);
		sm_config_set_in_pins(&config, 0);
		sm_config_set_in_shift(&config, false, true, 8);
	}
	sm_config_set_clkdiv(&config, (float)clock_hz /
		(requested * (spi ? SERIAL_PIO_SPI_CYCLES : SERIAL_PIO_UART_CYCLES)));
	pio_sm_init(pio, sm, offset, &config);
	uint32_t values = spi ? 2U | ((mode & 2) ? 4U : 0U) : 1U;

	pio_sm_set_pins_with_mask(pio, sm, values, spi ? 15 : 1);
	pio_sm_set_pindirs_with_mask(pio, sm, spi ? 14 : 1, spi ? 15 : 1);
	for (unsigned int pin = 0; pin < (spi ? 4U : 1U); pin++) {
		gpio_set_pulls(pin, false, false);
		pio_gpio_init(pio, pin);
	}
	return 0;
}

int serial_pio_uart_config(uint32_t baud, unsigned int bits, char parity, unsigned int stop)
{
	if (baud < 1200 || baud > 1000000) {
		return -EINVAL;
	}
	return configure(false, baud, bits, parity, stop, 0);
}

int serial_pio_spi_config(uint32_t hz, unsigned int mode)
{
	if (hz < 10000 || hz > 8000000) {
		return -EINVAL;
	}
	return configure(true, hz, 0, 'N', 0, mode);
}

static int start_dma(bool transmit, size_t size)
{
	struct dma_block_config block = {
		.source_address = transmit ? (uintptr_t)tx_words : (uintptr_t)&pio->rxf[sm],
		.dest_address = transmit ? (uintptr_t)&pio->txf[sm] : (uintptr_t)rx_words,
		.block_size = size * sizeof(uint32_t),
		.source_addr_adj = transmit ? DMA_ADDR_ADJ_INCREMENT : DMA_ADDR_ADJ_NO_CHANGE,
		.dest_addr_adj = transmit ? DMA_ADDR_ADJ_NO_CHANGE : DMA_ADDR_ADJ_INCREMENT,
	};
	struct dma_config transfer = {
		.channel_direction = transmit ? MEMORY_TO_PERIPHERAL : PERIPHERAL_TO_MEMORY,
		.source_data_size = 4,
		.dest_data_size = 4,
		.source_burst_length = 1,
		.dest_burst_length = 1,
		.block_count = 1,
		.head_block = &block,
		.dma_slot = RPI_PICO_DMA_DREQ_TO_SLOT(pio_get_dreq(pio, sm, transmit)),
		.dma_callback = dma_complete,
	};
	int channel = transmit ? tx_dma : rx_dma;
	int error = dma_config(dma_device, channel, &transfer);

	return error != 0 ? error : dma_start(dma_device, channel);
}

int serial_pio_transfer(const uint8_t *tx, uint8_t *rx, size_t size)
{
	if (sm < 0 || size == 0 || size > SERIAL_PIO_MAX_BYTES) {
		return -EINVAL;
	}
	for (size_t i = 0; i < size; i++) {
		tx_words[i] = is_spi ? (uint32_t)tx[i] << 24 :
			serial_pio_uart_word(tx[i], uart_bits, uart_parity, uart_stop);
	}
	pio_sm_restart(pio, sm);
	pio_sm_clear_fifos(pio, sm);
	pio_interrupt_clear(pio, sm);
	/* Seed the bit/byte counter before letting PIO touch the active frame. */
	pio_sm_put(pio, sm, is_spi ? size * 8 - 1 : size - 1);
	uint32_t side = is_spi ? pio_encode_sideset(1, (spi_mode >> 1)) : 0;

	pio_sm_exec(pio, sm, pio_encode_pull(false, true) | side);
	pio_sm_exec(pio, sm, pio_encode_mov(is_spi ? pio_x : pio_y, pio_osr) | side);
	pio_sm_exec(pio, sm, pio_encode_jmp(offset) | side);
	atomic_set(&completed, 0);
	atomic_set(&dma_error, 0);
	int error = is_spi ? start_dma(false, size) : 0;

	if (error == 0) {
		error = start_dma(true, size);
	}
	if (error == 0) {
		/* Prime TX before starting so the initial PULL cannot set TXSTALL. */
		int64_t prime_deadline = k_uptime_get() + 10;

		while (pio_sm_is_tx_fifo_empty(pio, sm) && atomic_get(&dma_error) == 0 &&
		       k_uptime_get() < prime_deadline) {
			k_sleep(K_MSEC(1));
		}
		if (pio_sm_is_tx_fifo_empty(pio, sm)) {
			error = atomic_get(&dma_error);
			error = error != 0 ? error : -ETIMEDOUT;
		}
	}
	if (error == 0) {
		uint32_t faults = (1U << (PIO_FDEBUG_TXSTALL_LSB + sm)) |
				  (1U << (PIO_FDEBUG_RXSTALL_LSB + sm));

		pio->fdebug = faults;
		pio_sm_set_enabled(pio, sm, true);
		unsigned int cycles = is_spi ? size * 8 :
			size * (1 + uart_bits + (uart_parity != 'N') + uart_stop + 1);
		int64_t deadline = k_uptime_get() + DIV_ROUND_UP((uint64_t)cycles * 1000, rate) + 20;
		unsigned int expected = is_spi ? 3 : 1;

		while (!pio_interrupt_get(pio, sm) || atomic_get(&completed) != expected) {
			error = atomic_get(&dma_error);
			if (error != 0 || k_uptime_get() >= deadline) {
				error = error != 0 ? error : -ETIMEDOUT;
				break;
			}
			k_sleep(K_MSEC(1));
		}
		if (error == 0 && (pio->fdebug & faults)) {
			error = -EPIPE;
		}
	}
	int stop_error = idle();

	if (error == 0 && stop_error == 0 && is_spi) {
		for (size_t i = 0; i < size; i++) {
			rx[i] = (uint8_t)rx_words[i];
		}
	}
	return stop_error != 0 ? stop_error : error;
}

int serial_pio_sm(void) { return sm; }
int serial_pio_tx_dma(void) { return tx_dma; }
int serial_pio_rx_dma(void) { return rx_dma; }
