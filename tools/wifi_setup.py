#!/usr/bin/env python3
"""Provision Wi-Fi from an ignored local file without printing its password."""

import argparse
import json
from pathlib import Path
import re
import time

from update import connect


ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def shell_quote(value):
    if any(character in value for character in "\r\n\0"):
        raise ValueError("Wi-Fi fields must not contain line breaks or NUL")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def command(dev, text, timeout=10):
    dev.write(text.encode() + b"\r")
    deadline = time.monotonic() + timeout
    reply = bytearray()
    while time.monotonic() < deadline:
        reply.extend(dev.read(4096))
        if b"signals> " in reply:
            return ANSI.sub("", reply.decode(errors="replace")).replace("\r", "")
    raise TimeoutError("No shell response while configuring Wi-Fi")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port")
    parser.add_argument("--config", type=Path,
                        default=Path(__file__).resolve().parent.parent / "local/wifi.json")
    args = parser.parse_args()
    args.host = None
    config = json.loads(args.config.read_text())
    client = connect(args)
    try:
        dev = client.transport.dev
        command(dev, "")
        reply = command(dev, "wifi cred add -s " + shell_quote(config["ssid"]) +
                        " -p " + shell_quote(config["password"]) + " -k 1")
        if any(error in reply.lower() for error in ["error", "failed", "unknown", "not found"]):
            raise RuntimeError("Could not save Wi-Fi credentials")
        command(dev, "wifi cred auto_connect", timeout=40)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            reply = command(dev, "signals status")
            match = re.search(r"wifi_ipv4=(\d+\.\d+\.\d+\.\d+)", reply)
            if match and match.group(1) != "0.0.0.0":
                command(dev, "signals ota on")
                output = {"host": match.group(1), "port": 1337}
                destination = args.config.parent / "device.json"
                destination.write_text(json.dumps(output) + "\n")
                print("Wi-Fi connected; OTA enabled; address saved to " + str(destination))
                print("Password was not printed or embedded in firmware")
                return
            time.sleep(1)
        raise TimeoutError("Wi-Fi did not obtain an IPv4 address")
    finally:
        client.transport.close()


if __name__ == "__main__":
    main()
