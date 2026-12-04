#include <errno.h>

#include <zephyr/app_version.h>
#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/dfu/mcuboot.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
#include <zephyr/shell/shell.h>
#include <zephyr/mgmt/mcumgr/transport/smp_udp.h>
#include <zephyr/net/dhcpv4.h>
#include <zephyr/net/net_if.h>
#include <zephyr/net/wifi_credentials.h>
#include <zephyr/net/wifi_mgmt.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/reboot.h>
#include <zephyr/version.h>
#include <pico/bootrom.h>

#include "generator.h"
#include "capture.h"

LOG_MODULE_REGISTER(signals, LOG_LEVEL_INF);

static const struct gpio_dt_spec heartbeat_led = GPIO_DT_SPEC_GET(DT_ALIAS(led0), gpios);
static atomic_t heartbeat_ticks;
static atomic_t heartbeat_error = ATOMIC_INIT(-ENODEV);
static bool ota_enabled = true;

BUILD_ASSERT(DT_NODE_HAS_COMPAT(DT_CHOSEN(zephyr_shell_uart), zephyr_cdc_acm_uart),
	     "The control shell requires USB CDC ACM");
BUILD_ASSERT(DT_SAME_NODE(DT_CHOSEN(zephyr_console), DT_NODELABEL(uart1)),
	     "Console and logs must use UART1");

static int cmd_info(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	shell_print(shell, "firmware=signals version=%s zephyr=%s",
		    APP_VERSION_STRING, KERNEL_VERSION_STRING);
	shell_print(shell, "control=usb-cdc log=uart1 tx=GP8 rx=GP9 baud=115200");
	shell_print(shell, "protocol_pins=GP0,GP1,GP2,GP3 modes=uart,spi,i2c,wave,modbus exclusive=1");
	shell_print(shell, "features=capture,info,status,heartbeat,reboot,bootsel,ota,mode,uart,spi,i2c,counter,standalone,program,wave,modbus frame_max=256 program_max=64");
	shell_print(shell, "wave_protocols=pwm,stepdir,encoder,i2s,manchester,dmanchester,nec,rc5,ws2812,i2c-write,onewire,can,lin,dmx,dshot,sent,ps2,microwire,smbus,sbus,crsf,hdlc,jtag,swd");
	shell_print(shell, "program_instruction_delay_us=0 wave_buffers=2 wave_completion=pio-irq wave_prefetch=1");
	shell_print(shell, "wave_chain_protocols=i2c-write wave_chain_stop=drain-queued-batch wave_batch_max=16 wave_batch_target_us=16000");
	shell_print(shell, "capture_channels=8 capture_pins=GP10-GP17 capture_max=65536 capture_rate_min=1000 capture_rate_max=10000000 capture_rates=1000,2000,5000,10000,20000,50000,100000,200000,500000,1000000,2000000,5000000,10000000 capture_smp_group=21315 capture_ring_bytes=131072 capture_block=2048 capture_stream_rates=1000,2000,5000,10000,20000 capture_policy=overwrite capture_pretrigger=10,50 capture_pretrigger_max=1000000");
	shell_print(shell, "upgrade=mcuboot-smp usb=shell ota=udp port=1337");
	return 0;
}

static int cmd_status(const struct shell *shell, size_t argc, char **argv)
{
	const struct device *control = DEVICE_DT_GET(DT_CHOSEN(zephyr_shell_uart));
	const struct device *console = DEVICE_DT_GET(DT_CHOSEN(zephyr_console));

	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	shell_print(shell, "uptime_ms=%lld control_ready=%u log_ready=%u",
		    (long long)k_uptime_get(), (unsigned int)device_is_ready(control),
		    (unsigned int)device_is_ready(console));
	generator_status(shell);
	capture_status(shell);
	shell_print(shell, "heartbeat_ticks=%ld led_error=%ld",
		    (long)atomic_get(&heartbeat_ticks), (long)atomic_get(&heartbeat_error));
	shell_print(shell, "confirmed=%u swap_type=%d ota_enabled=%u",
		    (unsigned int)boot_is_img_confirmed(), mcuboot_swap_type(),
		    (unsigned int)ota_enabled);
	struct net_if *iface = net_if_get_wifi_sta();
	struct net_in_addr *address = iface == NULL ? NULL :
		net_if_ipv4_get_global_addr(iface, NET_ADDR_PREFERRED);
	char address_text[NET_IPV4_ADDR_LEN];

	if (address != NULL && net_addr_ntop(NET_AF_INET, address, address_text,
					   sizeof(address_text)) != NULL) {
		shell_print(shell, "wifi_ipv4=%s", address_text);
	} else {
		shell_print(shell, "wifi_ipv4=none");
	}
	LOG_INF("Status queried over USB CDC");
	return 0;
}

static int cmd_reboot(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	if (capture_stop() != 0 || generator_stop() != 0) {
		shell_error(shell, "Cannot stop UART output");
		return -EBUSY;
	}
	shell_print(shell, "Rebooting through MCUboot");
	k_sleep(K_MSEC(250));
	sys_reboot(SYS_REBOOT_COLD);
	return 0;
}

static int cmd_bootsel(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	if (capture_stop() != 0 || generator_stop() != 0) {
		shell_error(shell, "Cannot stop UART output");
		return -EBUSY;
	}
	shell_print(shell, "Entering ROM BOOTSEL recovery");
	k_sleep(K_MSEC(250));
	reset_usb_boot(0, 0);
	return 0;
}

static int cmd_ota_on(const struct shell *shell, size_t argc, char **argv)
{
	int err;

	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	if (!ota_enabled) {
		err = smp_udp_open();
		if (err != 0) {
			shell_error(shell, "Cannot enable OTA transport: %d", err);
			return err;
		}
		ota_enabled = true;
	}
	shell_print(shell, "OTA transport enabled on UDP 1337; Wi-Fi connection required");
	return 0;
}

static int cmd_ota_off(const struct shell *shell, size_t argc, char **argv)
{
	int err;

	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	if (ota_enabled) {
		err = smp_udp_close();
		if (err != 0) {
			shell_error(shell, "Cannot disable OTA transport: %d", err);
			return err;
		}
		ota_enabled = false;
	}
	shell_print(shell, "OTA transport disabled");
	return 0;
}

SHELL_STATIC_SUBCMD_SET_CREATE(ota_commands,
	SHELL_CMD_ARG(on, NULL, "Enable Wi-Fi OTA transport", cmd_ota_on, 1, 0),
	SHELL_CMD_ARG(off, NULL, "Disable Wi-Fi OTA transport", cmd_ota_off, 1, 0),
	SHELL_SUBCMD_SET_END
);

SHELL_STATIC_SUBCMD_SET_CREATE(signals_commands,
	SHELL_CMD_ARG(info, NULL, "Show firmware version and available features", cmd_info, 1, 0),
	SHELL_CMD_ARG(status, NULL, "Show communication status and uptime", cmd_status, 1, 0),
	SHELL_CMD_ARG(reboot, NULL, "Reboot through MCUboot", cmd_reboot, 1, 0),
	SHELL_CMD_ARG(bootsel, NULL, "Enter ROM USB recovery", cmd_bootsel, 1, 0),
	SHELL_CMD(capture, &signals_capture_commands, "8-channel raw input on GP10..GP17", NULL),
	SHELL_CMD(ota, &ota_commands, "Control Wi-Fi OTA transport", NULL),
	SHELL_CMD(uart, &signals_uart_commands, "UART generator on GP0", NULL),
	SHELL_CMD(spi, &signals_spi_commands, "SPI controller on GP0..GP3", NULL),
	SHELL_CMD(i2c, &signals_i2c_commands, "I2C controller on GP0..GP1", NULL),
	SHELL_CMD(wave, &signals_wave_commands, "PIO pulse/encoder/I2S/Manchester/IR/WS2812 outputs", NULL),
	SHELL_CMD(modbus, &signals_modbus_commands, "Modbus RTU frame transmitter on GP0", NULL),
	SHELL_CMD(counter, &signals_counter_commands, "Increment/decrement a payload field", NULL),
	SHELL_CMD(program, &signals_program_commands, "Download and run a protocol flow on the MCU", NULL),
	SHELL_CMD_ARG(standalone, NULL, "<on|off>, continue output after USB control disconnects",
		      generator_standalone_command, 2, 0),
	SHELL_CMD_ARG(mode, NULL, "<uart|spi|i2c|wave|modbus|none>, stop and release before switching",
		      generator_mode_command, 2, 0),
	SHELL_SUBCMD_SET_END
);
SHELL_CMD_REGISTER(signals, &signals_commands, "Digital protocol generator", NULL);

int main(void)
{
	const struct device *control = DEVICE_DT_GET(DT_CHOSEN(zephyr_shell_uart));
	const struct device *console = DEVICE_DT_GET(DT_CHOSEN(zephyr_console));
	int err;

	if (!device_is_ready(console) || !device_is_ready(control)) {
		LOG_ERR("Control or log device is not ready");
		return -ENODEV;
	}

	LOG_INF("Signals %s: USB control, UART1 logs, protocol generator idle",
		APP_VERSION_STRING);
	struct net_if *iface = net_if_get_wifi_sta();

	if (iface != NULL) {
		net_dhcpv4_start(iface);
		if (!wifi_credentials_is_empty()) {
			err = net_mgmt(NET_REQUEST_WIFI_CONNECT_STORED, iface, NULL, 0);
			if (err != 0) {
				LOG_WRN("Cannot connect using stored Wi-Fi credentials: %d", err);
			}
		}
	}
	if (!gpio_is_ready_dt(&heartbeat_led)) {
		LOG_ERR("Heartbeat LED device is not ready");
		return -ENODEV;
	}

	err = gpio_pin_configure_dt(&heartbeat_led, GPIO_OUTPUT_INACTIVE);
	atomic_set(&heartbeat_error, err);
	if (err != 0) {
		LOG_ERR("Cannot configure heartbeat LED: %d", err);
		return err;
	}

	while (true) {
		err = gpio_pin_toggle_dt(&heartbeat_led);
		atomic_set(&heartbeat_error, err);
		if (err != 0) {
			LOG_WRN_RATELIMIT("Cannot update heartbeat LED: %d; retrying", err);
		} else {
			atomic_inc(&heartbeat_ticks);
		}
		k_sleep(K_MSEC(500));
	}
}
