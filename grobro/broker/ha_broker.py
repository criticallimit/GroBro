"""Managed optional HA MQTT broker, independent of Growatt TLS transport."""
from contextlib import contextmanager
import os
import base64
import hashlib
import secrets
from pathlib import Path
import socket
import subprocess
import time


def internal_enabled():
    mode = os.getenv("HA_BROKER", "external").strip().lower()
    if mode not in ("external", "builtin"):
        raise ValueError("HA_BROKER must be external or builtin")
    return mode == "builtin"


def internal_credentials():
    username = os.getenv("HA_BROKER_USER", "")
    password = os.getenv("HA_BROKER_PASS", "")
    if not username or not password or ":" in username or any(c in username + password for c in "\r\n\x00"):
        raise ValueError("Set valid HA_BROKER_USER and HA_BROKER_PASS before enabling the internal broker")
    return username, password


@contextmanager
def managed_ha_broker(*, host="0.0.0.0", port=1883):
    if not internal_enabled():
        yield
        return
    username, password = internal_credentials()
    directory = (Path.cwd() / "ha_broker").resolve()
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    password_file = directory / "passwords"
    config_file = directory / "mosquitto.conf"
    # Mosquitto's $7$ format: PBKDF2-HMAC-SHA512, 101 iterations.
    # Generate the hash directly; never store the cleartext password or pass it
    # on the command line. In particular, preserve spaces and colons.
    salt = secrets.token_bytes(12)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, 101)
    encoded = "$7$101$" + base64.b64encode(salt).decode("ascii") + "$" + base64.b64encode(digest).decode("ascii")
    fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(f"{username}:{encoded}\n")
    config_file.write_text(
        f"listener {port} {host}\n"
        "allow_anonymous false\n"
        f"password_file {password_file}\n"
        "persistence true\n"
        f"persistence_location {directory}/\n"
        "autosave_interval 60\n"
        "log_type error\n"
        "log_type warning\n"
        f"user {__import__('pwd').getpwuid(os.getuid()).pw_name}\n"
    )
    process = subprocess.Popen(["mosquitto", "-c", str(config_file)])
    try:
        deadline = time.monotonic() + 10
        while True:
            if process.poll() is not None:
                raise RuntimeError("Internal HA broker exited during startup")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                    break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Internal HA broker did not start")
                time.sleep(0.1)
        yield
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
