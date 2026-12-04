cmake_minimum_required(VERSION 3.28.0)

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(signals)

target_sources(app PRIVATE src/main.c src/generator.c src/i2c_scope.c src/i2c_scope_sequence.c
    src/program.c src/serial_pio.c src/serial_pio_program.c src/waveform.c src/wave_pio.c src/modbus_frame.c src/capture.c src/capture_codec.c src/capture_ring.c src/capture_scope.c)
