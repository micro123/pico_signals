#ifndef SIGNALS_CAPTURE_H
#define SIGNALS_CAPTURE_H
#include <zephyr/shell/shell.h>
extern const union shell_cmd_entry signals_capture_commands;
void capture_status(const struct shell *shell);
int capture_stop(void);
#endif
