"""Laboratory Work 2: runs every scenario of the lab against the real server.

    python test_all.py [--exe ./coffee.exe] [--port 5555]

Starts `coffee server`, connects many test clients through plain sockets,
checks the answers and writes:
    results/server_log.txt   the log of the server during all the tests
    results/test_report.md   every check with PASS/FAIL and the measured numbers
"""
import argparse
import os
import random
import re
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "results")
report = []          # lines of test_report.md
failures = 0


def note(text=""):
    print(text)
    report.append(text)


def check(cond, text):
    global failures
    if not cond:
        failures += 1
    note(f"- {'PASS' if cond else '**FAIL**'} — {text}")
    return cond


class Conn:
    """A test client: plain socket, line protocol."""

    def __init__(self, port, role=None):
        self.s = socket.create_connection(("127.0.0.1", port))
        self.buf = b""
        self.welcome = self.line()
        if role == "provider":
            self.send("ROLE provider")
            self.expect("OK")

    def send(self, text):
        self.s.sendall(text.encode() + b"\n")

    def raw(self, data):
        self.s.sendall(data)

    def line(self, timeout=10.0):
        self.s.settimeout(timeout)
        while b"\n" not in self.buf:
            data = self.s.recv(4096)
            if not data:
                raise ConnectionError("server closed")
            self.buf += data
        line, self.buf = self.buf.split(b"\n", 1)
        return line.decode()

    def expect(self, prefix, timeout=10.0, others=None):
        """Next line starting with prefix; other lines are kept in `others`."""
        end = time.perf_counter() + timeout
        while True:
            line = self.line(max(0.01, end - time.perf_counter()))
            if line.startswith(prefix):
                return line
            if others is not None:
                others.append(line)

    def ask(self, text, prefix=""):
        self.send(text)
        return self.expect(prefix)

    def menu(self):
        m = self.ask("MENU", "MENU")
        return {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", m)}

    def close(self):
        self.s.close()

    def reset(self):
        """Abort the connection: RST instead of FIN (like a crashed process)."""
        import struct
        self.s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self.s.close()


def order_id(line):
    return int(re.search(r"order=(\d+)", line).group(1))


def wait_for(pred, timeout=5.0):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def start_server(exe, port, *extra):
    log = open(os.path.join(RES, f"server_log{'' if not extra else '_' + str(port)}.txt"), "w", encoding="utf-8")
    p = subprocess.Popen([exe, "server", str(port), *extra], stdout=log, stderr=subprocess.STDOUT)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p, log
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("server did not start")


def server_log():
    with open(os.path.join(RES, "server_log.txt"), encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------------------

def task1(port):
    note("\n## Task 1 — one client\n")
    c = Conn(port)
    note(f"Welcome line: `{c.welcome}`\n")
    c.raw(b"ROLE provider\nDELIVER coffee 5 tea 5 croissant 5\nROLE client\n")   # make sure 2+1+1 is in stock
    c.expect("OK"); c.expect("DELIVERED"); c.expect("OK")
    m = c.menu()
    note(f"Menu: `{m}`")
    t0 = time.perf_counter()
    acc = c.ask("ORDER croissant 2 tea 1 coffee 1")
    t_acc = time.perf_counter() - t0
    check(acc.startswith("ACCEPTED") and "time=11s" in acc, f"`ORDER croissant 2 tea 1 coffee 1` -> `{acc}` after {t_acc*1000:.1f} ms (answered at once)")
    m2 = c.menu()
    check(m2["croissant"] == m["croissant"] - 2 and m2["tea"] == m["tea"] - 1 and m2["coffee"] == m["coffee"] - 1,
          f"products taken from the stock at once: {m} -> {m2}")
    rdy = c.expect("READY", timeout=20)
    t_rdy = time.perf_counter() - t0
    check(rdy == f"READY order={order_id(acc)}" and 10.8 < t_rdy < 11.8, f"`{rdy}` after {t_rdy:.2f} s (expected 2*2+3+4 = 11 s)")
    big = m2["coffee"] + 1
    r = c.ask(f"ORDER coffee {big}")
    check(r == f"REFUSED coffee left={m2['coffee']}", f"`ORDER coffee {big}` -> `{r}`")
    for bad in ["ORDER pizza 1", "ORDER coffee 0", "ORDER coffee -2", "ORDER coffee abc", "ORDER tea 1.5"]:
        r = c.ask(bad)
        check(r.startswith("ERROR"), f"`{bad}` -> `{r}`")
    check(c.menu() == m2, "refused and wrong orders did not change the stock")
    c.close()


def framing(port):
    note("\n## Task 1 — cutting the byte stream into messages\n")
    c = Conn(port)
    c.raw(b"ME")
    time.sleep(0.3)
    c.raw(b"N")
    time.sleep(0.3)
    c.raw(b"U\n")
    r = c.line()
    check(r.startswith("MENU"), f"`MENU` sent in 3 pieces (`ME`, `N`, `U\\n`, 300 ms apart) -> one answer `{r[:40]}...`")
    c.raw(b"MENU\nHELP\nMENU\n")
    rs = [c.line() for _ in range(3)]
    check([x.split()[0] for x in rs] == ["MENU", "HELP", "MENU"], "`MENU\\nHELP\\nMENU\\n` in one send -> 3 answers in order: " + ", ".join(x.split()[0] for x in rs))
    for ch in b"MENU\r\n":
        c.raw(bytes([ch]))
        time.sleep(0.02)
    r = c.line()
    check(r.startswith("MENU"), "`MENU\\r\\n` sent byte by byte -> one answer (the `\\r` of Windows line endings is ignored)")
    c.close()


def task2(port, workers):
    note(f"\n## Task 2 — many clients ({workers} workers)\n")
    prov = Conn(port, "provider")
    n = workers + 10
    prov.ask(f"DELIVER croissant {n}", "DELIVERED")

    # 1. more clients than workers, all order at the same moment (2 s each)
    clients = [Conn(port) for _ in range(n)]
    times = [None] * n
    barrier = threading.Barrier(n)

    def run(i):
        c = clients[i]
        barrier.wait()
        t0 = time.perf_counter()
        c.ask("ORDER croissant 1", "ACCEPTED")
        c.expect("READY", timeout=30)
        times[i] = time.perf_counter() - t0

    ths = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in ths: t.start()
    for t in ths: t.join()
    first = sorted(times)
    w1 = sum(1 for t in times if t < 3.0)
    w2 = sum(1 for t in times if 3.5 < t < 5.0)
    note(f"{n} clients ordered 1 croissant (2 s) at the same moment. Times until READY (s): "
         f"{', '.join(f'{t:.2f}' for t in first)}")
    check(w1 == workers and w2 == n - workers,
          f"{w1} orders ready after ~2 s (one per worker), the other {w2} waited in the queue and were ready after ~4 s")
    for c in clients: c.close()

    # 2. a client that has ordered goes on asking while it waits
    c = Conn(port)
    t0 = time.perf_counter()
    a1 = c.ask("ORDER croissant 1", "ACCEPTED")
    m = c.ask("MENU", "MENU")
    t_menu = time.perf_counter() - t0
    a2 = c.ask("ORDER croissant 1", "ACCEPTED")
    r = [c.expect("READY", timeout=10), c.expect("READY", timeout=10)]
    check(t_menu < 0.5 and sorted(r) == sorted([f"READY order={order_id(a1)}", f"READY order={order_id(a2)}"]),
          f"while order {order_id(a1)} was prepared the same client got MENU after {t_menu*1000:.0f} ms and ordered again ({a2}); both READY arrived")
    c.close()

    # 3. the last croissants: many clients at the same moment
    note("\n### The last croissant\n")
    note("| Round | Croissants in stock | Clients ordering 1 at the same moment | ACCEPTED | REFUSED | Stock after | Correct |")
    note("|---:|---:|---:|---:|---:|---:|---|")
    ok_all = True
    for rnd, left in enumerate([1, 1, 2, 3, 5], 1):
        full = prov.menu()["croissant"]
        if full < left:
            prov.ask(f"DELIVER croissant {left}", "DELIVERED")
            full = prov.menu()["croissant"]
        # a "hoarder" client holds all croissants but `left`, so that only the last ones remain
        hoarder = Conn(port)
        if full > left:
            hoarder.ask(f"ORDER croissant {full - left}", "ACCEPTED")
        stock = prov.menu()["croissant"]
        n = stock + 10
        cl = [Conn(port) for _ in range(n)]
        res = [None] * n
        bar = threading.Barrier(n)

        def go(i):
            bar.wait()
            res[i] = cl[i].ask("ORDER croissant 1")

        ths = [threading.Thread(target=go, args=(i,)) for i in range(n)]
        for t in ths: t.start()
        for t in ths: t.join()
        acc = sum(1 for x in res if x.startswith("ACCEPTED"))
        ref = sum(1 for x in res if x.startswith("REFUSED"))
        after = prov.menu()["croissant"]
        ok = acc == stock and ref == n - stock and after == 0
        ok_all &= ok
        note(f"| {rnd} | {stock} | {n} | {acc} | {ref} | {after} | {'yes' if ok else '**no**'} |")
        for c in cl: c.close()           # their orders are cancelled -> croissants come back
        hoarder.close()
        wait_for(lambda: prov.menu()["croissant"] == full)
    check(ok_all, "in every round exactly as many clients got a croissant as there were croissants; never a negative stock")
    prov.close()


def task3(port):
    note("\n## Task 3 — the provider\n")
    c = Conn(port)
    r = c.ask("DELIVER coffee 20 croissant 10")
    check(r == "ERROR only the provider can deliver", f"client `DELIVER coffee 20 croissant 10` -> `{r}`")

    prov = Conn(port, "provider")
    p2 = Conn(port)
    r = p2.ask("ROLE provider")
    check(r.startswith("ERROR"), f"a second provider -> `{r}`")
    p2.close()

    before = prov.menu()
    r = prov.ask("DELIVER coffee 20 croissant 10", "DELIVERED")
    check(f"coffee={before['coffee'] + 20}" in r and f"croissant={before['croissant'] + 10}" in r,
          f"provider `DELIVER coffee 20 croissant 10` -> `{r}` (was {before})")

    # alert at once when tea falls below 5
    tea = prov.menu()["tea"]
    if tea < 6:
        prov.ask("DELIVER tea 10", "DELIVERED"); tea += 10
    c.ask(f"ORDER tea {tea - 5}", "ACCEPTED")           # tea = 5, no alert yet
    t0 = time.perf_counter()
    c.ask("ORDER tea 2", "ACCEPTED")                     # tea = 3 -> alert
    al = prov.expect("ALERT tea", timeout=2)
    check(al.startswith("ALERT tea=3"), f"client ordered tea 5 -> 3: provider got `{al}` {1000*(time.perf_counter()-t0):.1f} ms later, without asking")
    prov.ask("DELIVER tea 30", "DELIVERED")
    if prov.menu()["coffee"] < 10:
        prov.ask("DELIVER coffee 10", "DELIVERED")

    # provider not connected: the alert waits for it
    prov.close()
    time.sleep(0.2)
    co = c.menu()["coffee"]
    c.ask(f"ORDER coffee {co - 2}", "ACCEPTED")
    p3 = Conn(port, "provider")
    al = p3.expect("ALERT coffee", timeout=2)
    check(al.startswith("ALERT coffee=2"), f"coffee fell to 2 with no provider; the provider connected and got `{al}` at once")
    p3.ask("DELIVER coffee 40", "DELIVERED")

    # deliveries and orders at the same moment: no change lost
    c.close()                                          # cancels c's orders, coffee/tea come back
    time.sleep(0.3)
    s0 = p3.menu()["croissant"]
    n_cl, per = 8, 15
    clients = [Conn(port) for _ in range(n_cl)]
    accepted = [0] * n_cl
    bar = threading.Barrier(n_cl + 1)

    def buyer(i):
        bar.wait()
        for _ in range(per):
            if clients[i].ask("ORDER croissant 1").startswith("ACCEPTED"):
                accepted[i] += 1

    def deliverer():
        bar.wait()
        for _ in range(100):
            p3.ask("DELIVER croissant 1", "DELIVERED")

    ths = [threading.Thread(target=buyer, args=(i,)) for i in range(n_cl)] + [threading.Thread(target=deliverer)]
    for t in ths: t.start()
    for t in ths: t.join()
    s1 = p3.menu()["croissant"]
    acc = sum(accepted)
    check(s1 == s0 + 100 - acc, f"{n_cl} clients sent {n_cl*per} orders of 1 croissant while the provider sent 100 deliveries of 1 croissant, "
                                f"at the same time: {s0} + 100 − {acc} accepted = {s0 + 100 - acc}, stock = {s1}")
    for cl in clients: cl.close()
    time.sleep(0.3)
    return p3


def task4(port, exe, prov):
    note("\n## Task 4 — when things go wrong\n")

    # a. client closes while its order is being prepared
    watcher = Conn(port)
    m0 = watcher.menu()
    c = Conn(port)
    a = c.ask("ORDER coffee 3", "ACCEPTED")
    time.sleep(1.0)
    c.close()
    ok = wait_for(lambda: watcher.menu() == m0, 2)
    oid = order_id(a)
    check(ok and f"CANCELLED order={oid} while worker" in server_log(),
          f"client closed the connection 1 s into a 12 s order ({a}): the worker stopped, stock back to {watcher.menu()}")

    # b. client killed (RST) with orders still waiting in the queue
    c = Conn(port)
    m0 = watcher.menu()
    need = 40
    if m0["croissant"] < need:
        prov.ask(f"DELIVER croissant {need}", "DELIVERED")
    m0 = watcher.menu()
    ids = [order_id(c.ask("ORDER croissant 1", "ACCEPTED")) for _ in range(need)]
    time.sleep(0.5)
    c.reset()
    ok = wait_for(lambda: watcher.menu() == m0, 3)
    log = server_log()
    nq = sum(1 for i in ids if f"CANCELLED order={i} (was waiting in the queue)" in log)
    npre = sum(1 for i in ids if f"CANCELLED order={i} while worker" in log)
    check(ok and nq + npre == need and nq > 0,
          f"client aborted the connection (RST) with {need} orders: {npre} being prepared were stopped, {nq} waiting in the queue were removed; stock back to {m0['croissant']} croissants")

    # c. a real client process is killed
    p = subprocess.Popen([exe, "client", "127.0.0.1", str(port)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    m0 = watcher.menu()
    p.stdin.write("ORDER tea 2\n"); p.stdin.flush()
    time.sleep(1.0)
    p.kill()
    p.wait()
    ok = wait_for(lambda: watcher.menu() == m0, 3)
    check(ok, f"`coffee client` process killed 1 s after `ORDER tea 2`: server noticed, stock back to {watcher.menu()}")

    # d. invalid input: every one gets an ERROR, the connection and the others go on
    note("\nInvalid input, all on one connection; after each one a second client asks MENU:\n")
    c = Conn(port)
    other = Conn(port)
    rnd = random.Random(7)
    cases = [
        ("unknown command", b"COFFEE PLEASE\n"),
        ("missing parameter", b"ORDER\n"),
        ("missing quantity", b"ORDER coffee\n"),
        ("wrong parameter", b"ORDER coffee lots\n"),
        ("zero", b"ORDER tea 0\n"),
        ("negative", b"ORDER tea -1\n"),
        ("huge number", b"ORDER tea 99999999999999999999\n"),
        ("extra parameter", b"MENU please\n"),
        ("wrong role", b"ROLE king\n"),
        ("empty line", b"\n"),
        ("too long (1000 bytes)", b"A" * 1000 + b"\n"),
        ("too long, no newline (5000 bytes)", b"B" * 5000),
        ("random bytes", bytes(rnd.randrange(256) for _ in range(200)).replace(b"\n", b"x") + b"\n"),
        ("NUL and 0xFF bytes", b"MENU\x00\xff\n"),
    ]
    note("| Input | Answer | Other client served in |")
    note("|---|---|---:|")
    ok = True
    for name, data in cases:
        c.raw(data)
        if name.startswith("too long, no newline"):
            r = c.line()
            c.raw(b"\n")                                 # end of the ignored message
        else:
            r = c.line()
        t0 = time.perf_counter()
        other.menu()
        dt = (time.perf_counter() - t0) * 1000
        ok &= r.startswith("ERROR") and dt < 200
        note(f"| {name} | `{r[:90]}` | {dt:.1f} ms |")
    r = c.ask("MENU")
    check(ok and r.startswith("MENU"), "every invalid input got an ERROR, the same connection still works (`MENU` -> MENU), the other client was never blocked")
    c.close(); other.close()

    # e. the provider disappears: the shop goes on
    prov.reset()
    time.sleep(0.3)
    c = Conn(port)
    r = c.ask("ORDER croissant 1", "ACCEPTED")
    check(r.startswith("ACCEPTED") and "PROVIDER GONE" in server_log(),
          f"provider aborted its connection; a client still orders: `{r}`")
    c.close()
    watcher.close()


def clients_programs(port, exe):
    note("\n## The interactive programs\n")
    for name, cmd in [("C++ client (`coffee client`)", [exe, "client", "127.0.0.1", str(port)]),
                      ("Python client (`client.py client`) — bonus: another language",
                       [sys.executable, os.path.join(HERE, "client.py"), "client", "127.0.0.1", str(port)])]:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line, pause in [("MENU", 0.3), ("ORDER croissant 1", 0.3), ("MENU", 2.5), ("deliver tea 5", 0.3), ("QUIT", 0)]:
            p.stdin.write(line + "\n"); p.stdin.flush()
            time.sleep(pause)
        out, _ = p.communicate(timeout=10)
        ok = "ACCEPTED" in out and "READY" in out and "ERROR only the provider" in out and "BYE" in out
        check(ok and p.returncode == 0, f"{name}: menu, order, READY while idle, error, quit; exit code {p.returncode}")
        lines = [ln[2:] if ln.startswith("> ") else ln for ln in out.replace("\r", "\n").splitlines()]
        note("```\n" + "\n".join(ln for ln in lines if ln.replace(">", "").strip()) + "\n```")


def server_gone(exe, port):
    note("\n## The server disappears\n")
    srv, log = start_server(exe, port, "--workers", "2")
    outs = []
    for cmd in ([exe, "client", "127.0.0.1", str(port)], [exe, "provider", "127.0.0.1", str(port)],
                [sys.executable, os.path.join(HERE, "client.py"), "client", "127.0.0.1", str(port)]):
        outs.append(subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
    time.sleep(1.0)
    srv.kill(); srv.wait(); log.close()
    for p, name in zip(outs, ["C++ client", "C++ provider", "Python client"]):
        try:
            out, _ = p.communicate(timeout=5)
            check("server closed the connection" in out and p.returncode == 0, f"{name}: ended by itself (exit {p.returncode}) with `{out.strip().splitlines()[-1]}`")
        except subprocess.TimeoutExpired:
            p.kill()
            check(False, f"{name} did not end")


def persistence(exe, port):
    note("\n## Bonus — the stock is kept when the server restarts\n")
    path = os.path.join(RES, "stock.txt")
    if os.path.exists(path):
        os.remove(path)
    srv, log = start_server(exe, port, "--stock", path)
    p = Conn(port, "provider")
    p.ask("DELIVER coffee 7 tea 8 croissant 9", "DELIVERED")
    c = Conn(port)
    c.ask("ORDER tea 1", "ACCEPTED")
    m1 = c.menu()
    srv.kill(); srv.wait(); log.close()
    srv, log = start_server(exe, port, "--stock", path)
    m2 = Conn(port).menu()
    srv.kill(); srv.wait(); log.close()
    check(m1 == m2, f"stock before the server was killed: {m1}; after the restart: {m2}")


def workers_experiment(exe, port, cpus):
    note("\n## Experiment — number of workers (Task 2, question 4)\n")
    n = 2 * cpus
    note(f"{n} clients order 1 croissant (2 s) at the same moment; the server is started with different `--workers`.\n")
    note("| Workers | Last READY after (s) | Orders ready after ~2 s | Server threads while busy |")
    note("|---:|---:|---:|---:|")
    for w in (cpus // 2, cpus, 2 * cpus):
        srv, log = start_server(exe, port, "--workers", str(w))
        p = Conn(port, "provider")
        p.ask(f"DELIVER croissant {n}", "DELIVERED")
        cl = [Conn(port) for _ in range(n)]
        times = [0.0] * n
        bar = threading.Barrier(n)

        def go(i):
            bar.wait()
            t0 = time.perf_counter()
            cl[i].ask("ORDER croissant 1", "ACCEPTED")
            cl[i].expect("READY", timeout=60)
            times[i] = time.perf_counter() - t0

        ths = [threading.Thread(target=go, args=(i,)) for i in range(n)]
        for t in ths: t.start()
        time.sleep(1.0)
        threads = "?"
        if os.name == "nt":
            q = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {srv.pid}).Threads.Count"],
                               capture_output=True, text=True)
            threads = q.stdout.strip() or "?"
        for t in ths: t.join()
        note(f"| {w} | {max(times):.2f} | {sum(1 for t in times if t < 3)} | {threads} |")
        for c in cl: c.close()
        p.close()
        srv.kill(); srv.wait(); log.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=os.path.join(HERE, "coffee.exe" if os.name == "nt" else "coffee"))
    ap.add_argument("--port", type=int, default=5555)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    os.makedirs(RES, exist_ok=True)
    workers = os.cpu_count()

    note("# Test report — Laboratory Work 2\n")
    note(f"Generated by `test_all.py` on {time.strftime('%Y-%m-%d %H:%M')}. Server: `{os.path.basename(args.exe)} server {args.port}`, "
         f"{workers} workers (= logical processors). Server log: `server_log.txt`.")
    srv, log = start_server(args.exe, args.port)
    try:
        task1(args.port)
        framing(args.port)
        task2(args.port, workers)
        prov = task3(args.port)
        task4(args.port, args.exe, prov)
        clients_programs(args.port, args.exe)
    finally:
        srv.kill(); srv.wait(); log.close()
    server_gone(args.exe, args.port + 1)
    persistence(args.exe, args.port + 2)
    workers_experiment(args.exe, args.port + 3, workers)

    note(f"\n**{'All checks passed' if failures == 0 else f'{failures} check(s) failed'}.**")
    with open(os.path.join(RES, "test_report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
