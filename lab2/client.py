"""Laboratory Work 2: coffee shop client / provider written in Python.

Bonus: the server is C++ (coffee.cpp), this client is Python; they speak the
same line protocol. Only the plain `socket` module is used.

    python client.py client   <host> <port>
    python client.py provider <host> <port>
"""
import os
import socket
import sys
import threading

out_lock = threading.Lock()
quitting = False


def show(text, prompt=True):
    with out_lock:
        # '\r' puts the message over the prompt: it appears at once, even while typing
        sys.stdout.write("\r<< " + text + "\n" + ("> " if prompt else ""))
        sys.stdout.flush()


def receiver(sock):
    buf = b""
    while True:
        try:
            data = sock.recv(1024)
        except OSError:
            data = b""
        if not data:
            break
        buf += data
        while b"\n" in buf:                      # one message = one line
            line, buf = buf.split(b"\n", 1)
            show(line.rstrip(b"\r").decode("ascii", "replace"))
    show("disconnected" if quitting else "the server closed the connection; exiting", prompt=False)
    sock.close()
    os._exit(0)                                  # the main thread may be blocked in input()


def main():
    global quitting
    if len(sys.argv) != 4 or sys.argv[1] not in ("client", "provider"):
        print(__doc__)
        sys.exit(1)
    role, host, port = sys.argv[1], sys.argv[2], int(sys.argv[3])

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.connect((host, port))
    except OSError as e:
        print(f"cannot connect to {host}:{port}: {e}")
        sys.exit(1)
    print(f"connected to {host}:{port} as {role} (Python client; type HELP, QUIT to leave)")
    if role == "provider":
        sock.sendall(b"ROLE provider\n")

    threading.Thread(target=receiver, args=(sock,), daemon=True).start()

    with out_lock:
        sys.stdout.write("> ")
        sys.stdout.flush()
    try:
        for line in sys.stdin:
            line = line.rstrip("\r\n")
            if not line:
                continue
            if line.upper().startswith("QUIT"):
                quitting = True
            sock.sendall(line.encode("ascii", "replace") + b"\n")
            with out_lock:
                sys.stdout.write("> ")
                sys.stdout.flush()
    except (OSError, KeyboardInterrupt):
        pass
    quitting = True
    try:
        sock.shutdown(socket.SHUT_WR)            # no more commands; wait for the server to close
    except OSError:
        pass
    threading.Event().wait()                     # receiver ends the process


if __name__ == "__main__":
    main()
