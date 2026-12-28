"""Serial, numbered loopback requests for a disposable two-container Pod."""

import json
import socket
import sys
import time

TARGET = ("127.0.0.1", 23819)
COUNT = 300


def mark(i, kind):
    mono = time.monotonic_ns()
    wall = time.time_ns()
    print(json.dumps([i, kind, wall, mono]), flush=True)


def series(sock, role):
    sock.settimeout(5)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with sock.makefile("rb") as reader:
        for i in range(1, COUNT + 1):
            tag = f"{i}\n".encode("ascii")
            if role == "client":
                mark(i, 0)
                sock.sendall(tag)
                if reader.readline(16) != tag:
                    raise RuntimeError("invalid response")
                mark(i, 3)
            else:
                if reader.readline(16) != tag:
                    raise RuntimeError("invalid request")
                mark(i, 1)
                until = time.monotonic_ns() + 200_000_000
                while (left := until - time.monotonic_ns()) > 0:
                    time.sleep(left / 1e9)
                mark(i, 2)
                sock.sendall(tag)
    print("done", flush=True)


def main(role):
    if role == "server":
        with socket.socket() as listener:
            listener.bind(TARGET)
            listener.listen(1)
            listener.settimeout(25)
            conn, peer = listener.accept()
            with conn:
                if peer[0] != TARGET[0]:
                    raise ValueError("unexpected peer")
                series(conn, role)
    elif role == "client":
        end = time.monotonic() + 20
        while True:
            try:
                conn = socket.create_connection(TARGET, timeout=2)
                break
            except ConnectionRefusedError:
                if time.monotonic() >= end:
                    raise
                time.sleep(0.2)
        with conn:
            series(conn, role)
    else:
        raise ValueError("role")


if __name__ == "__main__":
    main(sys.argv[1])
