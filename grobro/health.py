"""Check the running local Ingress service without polling Growatt devices."""
from __future__ import annotations

import http.client
import os
import sys


def check(port: int | None = None) -> bool:
    connection = None
    try:
        port = int(os.getenv("INGRESS_PORT", "8099")) if port is None else port
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/healthz")
        response = connection.getresponse()
        return response.status == 200 and response.read(3) == b"ok"
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        if connection is not None:
            connection.close()


def main() -> int:
    healthy = check()
    print("Ingress responsive" if healthy else "Ingress unavailable")
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
