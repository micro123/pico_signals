#ifndef SIGNALS_GENERATOR_H
#define SIGNALS_GENERATOR_H

#include <zephyr/shell/shell.h>

extern const union shell_cmd_entry signals_uart_commands;
extern const union shell_cmd_entry signals_spi_commands;
extern const union shell_cmd_entry signals_i2c_commands;
extern const union shell_cmd_entry signals_wave_commands;
extern const union shell_cmd_entry signals_modbus_commands;
extern const union shell_cmd_entry signals_counter_commands;
extern const union shell_cmd_entry signals_program_commands;
int generator_mode_command(const struct shell *shell, size_t argc, char **argv);
int generator_standalone_command(const struct shell *shell, size_t argc, char **argv);
void generator_status(const struct shell *shell);
int generator_stop(void);
int generator_capture_begin(void);
void generator_capture_end(void);

#endif
