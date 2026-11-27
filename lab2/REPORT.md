# Laboratory Work 2: A Coffee Shop Server

**Students:** Cojan Adrian FAF-243, 
              Buliga Vladislav FAF-243
**Course:** Network Programming (PR), Technical University of Moldova, FCIM
**Date:** 27.11.2026

---

## 1. Hardware and software

| Item | Value |
|---|---|
| CPU | 12th Gen Intel Core i7-12700H |
| Physical cores / logical processors | 14 / **20** — 6 performance (P) cores with Hyper-Threading (2 logical each) + 8 efficiency (E) cores |
| RAM | 16 GB |
| Operating system | Windows 11 Home (build 26300), x64 |
| Language / compiler | C++17, g++ 14.2.0 (MinGW-w64, UCRT, POSIX threads), `-O2 -static`, linked with `ws2_32` |
| Sockets | Winsock 2: `socket`, `bind`, `listen`, `accept`, `connect`, `send`, `recv`, `shutdown`, `closesocket` |
| Threads | `std::thread`, `std::mutex`, `std::condition_variable` (native OS threads) |
| Bonus client / tests | Python 3.11.9, `socket` and `threading` modules only |

---

## 2. Implementation

Everything is in one program, `coffee.cpp`; the role is chosen on the command line:
`coffee server 5000`, `coffee client 127.0.0.1 5000`, `coffee provider 127.0.0.1 5000`.
`client.py` is the same client written in Python (bonus). `test_all.py` starts the server, plays every scenario
of the lab with many clients at once and writes `results/test_report.md` and `results/server_log.txt`.

No wrapper is used: only the socket calls above, with a few `#if _WIN32` lines so that the same code also
compiles with BSD sockets on Linux/macOS (`closesocket`/`close`, `WSAGetLastError`/`errno`).

### 2.1 Protocol

Text, one message per line, ended by `\n` (a `\r` before it is ignored, so Windows line endings work).
A message has at most **256 bytes**. Commands are case-insensitive.

| Client → server | Server → client |
|---|---|
| `MENU` | `MENU coffee=23 tea=40 croissant=12 \| time: coffee 4s, tea 3s, croissant 2s` |
| `ORDER croissant 2 tea 1 coffee 1` | `ACCEPTED order=7 time=11s` at once, `READY order=7` when prepared, or `REFUSED croissant left=1` |
| `ROLE provider` / `ROLE client` | `OK role=provider` |
| `DELIVER coffee 20 croissant 10` | `DELIVERED coffee=43 tea=40 croissant=22` (only the provider) |
| `HELP`, `QUIT` | `HELP ...`, `BYE` |
| anything wrong | `ERROR <reason>` |
| — | `ALERT croissant=4 (below 5)` — sent to the provider without a request |

### 2.2 Threads of the server

* **Main thread** — owns the **listening socket**; loops on `accept()`. For every accepted socket it sets
  keep-alive and a 5 s send timeout, creates a `Connection` object and starts one **connection thread**.
* **Connection thread** (one per client / provider) — `recv()` loop, cuts the bytes into lines, executes
  the commands, answers. When the connection ends it cancels all orders of its client.
* **Workers** — `std::thread::hardware_concurrency()` = **20** threads, created at start. Each one takes the
  oldest order from the queue, "prepares" it by waiting `time` seconds and sends `READY`.

### 2.3 Shared data and how it is protected

| Data | Used by | Protection |
|---|---|---|
| stock (3 counters) | connection threads (order, delivery, menu, cancel), workers (give back after a cancel) | `stock_mtx`; check **and** take in one critical section |
| order queue (`std::deque`) | connection threads (push, remove on cancel), workers (pop) | `q_mtx` + `q_cv` (workers sleep while it is empty) |
| state of each order (`Queued → Preparing → Done / Cancelled`) and its `cancel` flag | connection thread of its client, the worker that prepares it | the same `q_mtx`; `cancel_cv` wakes a preparing worker |
| the socket of a connection, for sending | its connection thread (answers) and any worker (`READY`) or other connection thread (`ALERT`) | `send_mtx` of the connection: one whole line per lock |
| who is the provider (`provider_` pointer) | all connection threads | `prov_mtx` |
| order numbers | connection threads | `std::atomic<int>` |
| the log (`std::cout`) | everybody | `g_log_mtx` |
| the `Connection` object itself | connection thread, workers holding its orders | `std::shared_ptr` (see Task 2, question 3) |

The list of orders of one client is a local variable of its connection thread, so it needs no lock.

### 2.4 Server log

Every connection, order (accepted, refused, preparing, ready, cancelled), delivery, alert and error has one
line with the time and the endpoint of the client. Excerpt from `results/server_log.txt`:

```
[11:29:04.570] server                STOCK random: coffee=40 tea=17 croissant=33
[11:29:04.571] server                LISTEN on port 5555, 20 workers (logical processors: 20)
...
[11:29:04.827] 127.0.0.1:49742       ORDER ACCEPTED order=1 coffee=1 tea=1 croissant=2 time=11s, in queue: 1
[11:29:04.827] 127.0.0.1:49742       PREPARING order=1 by worker 1 (11s), still in queue: 0
[11:29:15.848] 127.0.0.1:49742       ORDER REFUSED coffee=45: coffee left=44
[11:29:15.848] 127.0.0.1:49742       ERROR unknown product 'pizza' (products: coffee, tea, croissant)
[11:29:15.849] 127.0.0.1:49742       READY order=1 by worker 1
...
[11:29:22.968] 127.0.0.1:49846       ALERT sent to the provider: tea=3
[11:29:23.169] server                ALERT coffee=2: no provider connected, it gets the alert when it connects
[11:29:23.170] 127.0.0.1:49848       ALERT sent to the provider on connect: coffee=2
...
[11:29:23.792] 127.0.0.1:49858       ORDER ACCEPTED order=168 coffee=3 time=12s, in queue: 1
[11:29:23.792] 127.0.0.1:49858       PREPARING order=168 by worker 15 (12s), still in queue: 0
[11:29:24.793] 127.0.0.1:49858       DISCONNECT: connection closed by the client
[11:29:24.793] 127.0.0.1:49858       CANCELLED order=168 while worker 15 was preparing it; products back to stock: coffee=3
```

(The `READY` line comes after the next two lines because the worker writes it *after* the send succeeded; the
client had already received `READY` and sent its next commands.)

All the numbers below are from one run of `python test_all.py` (`results/test_report.md`):
**all checks passed**.

---

## 3. Task 1 — one client

| Check | Result |
|---|---|
| Stock at start | random 10–50 of each, e.g. `coffee=40 tea=17 croissant=33` |
| `ORDER croissant 2 tea 1 coffee 1` | `ACCEPTED order=1 time=11s` after **0.1 ms**; stock changed at once (croissant 38 → 36, tea 22 → 21, coffee 45 → 44) |
| `READY order=1` | after **11.02 s** (2·2 + 3 + 4 = 11 s) |
| `ORDER coffee 45` with 44 in stock | `REFUSED coffee left=44` |
| `ORDER pizza 1`, `coffee 0`, `coffee -2`, `coffee abc`, `tea 1.5` | `ERROR unknown product 'pizza' ...`, `ERROR quantity '0' for coffee is not a positive number`, ... |
| stock after refused / wrong orders | unchanged |
| `ME` + `N` + `U\n` sent 300 ms apart | **one** `MENU` answer |
| `MENU\nHELP\nMENU\n` in **one** send | **three** answers, in order |
| `MENU\r\n` sent byte by byte | one answer |

### Answers

**1. How does your code cut the received bytes into messages? What does it do when a message arrives in two
pieces, or two messages arrive in one receive?**
TCP gives a stream of bytes, not messages, so the protocol puts a delimiter after every message: `\n`.
Each connection thread has its own buffer `buf` (`std::string`). After every `recv()` it goes through the
received bytes one by one: a byte that is not `\n` is appended to `buf`; at `\n` the content of `buf` is one
complete message — it is processed and `buf` is cleared.
* **Two pieces:** the first `recv()` returns `ME`; there is no `\n`, so nothing is processed and `ME` stays in
  `buf`. The next `recv()` brings `NU\n`; at `\n` the buffer holds `MENU` and the command is executed once.
  (Tested: `ME`, `N`, `U\n` sent 300 ms apart → exactly one answer.)
* **Two messages in one receive:** the loop does not stop at the first `\n`; it processes `MENU`, clears the
  buffer, continues with `HELP`, and so on. (Tested: `MENU\nHELP\nMENU\n` in one `send` → three answers.)
* A line longer than 256 bytes is not allowed to grow the buffer: at byte 257 the server answers
  `ERROR message too long`, empties the buffer and ignores everything up to the next `\n`, then continues
  normally. So a client cannot make the server use unlimited memory.

The clients do the same with the answers of the server (they can also arrive split or joined).

**2. Why does the server answer at once, and tell the client later that the order is ready? What would the
client see otherwise?**
The preparation takes seconds (11 s here), or much longer if all workers are busy and the order waits in the
queue. The decision whether the order is accepted, however, is immediate: the products are checked and taken
from the stock at once. So the server answers immediately with the number and the time — the client knows its
order is accepted and its products are reserved, and the user can go on (ask the menu, order again). `READY`
comes later, carrying the order number, so the client knows *which* order is ready.
Otherwise the client would see **nothing** for 11 s or more after pressing Enter: it could not tell an
accepted order from a slow or dead server, nor whether the products were still available. If the connection
thread itself waited for the preparation, it would also stop reading that client's messages for that time,
and the client could not ask for the menu or order again while waiting (Task 2). In my server the
connection thread never waits for a preparation; only the workers do.

---

## 4. Task 2 — many clients

**More clients than workers.** 30 clients (20 workers) ordered 1 croissant (2 s) at the same moment:

| Orders | Time until READY |
|---:|---|
| 20 | 2.01 s — one per worker, at once |
| 10 | 4.03 s — waited in the queue for a free worker, then 2 s more |

**A client goes on while its order is prepared:** it ordered, got `MENU` 0 ms later, ordered again, and got both
`READY`s.

**The last croissant.** A "hoarder" client holds all croissants but *k*, then *k* + 10 clients order 1 croissant
each at the same moment (they all wait on a barrier, then send):

| Round | Croissants in stock | Clients ordering at the same moment | ACCEPTED | REFUSED | Stock after |
|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 11 | 1 | 10 | 0 |
| 2 | 1 | 11 | 1 | 10 | 0 |
| 3 | 2 | 12 | 2 | 10 | 0 |
| 4 | 3 | 13 | 3 | 10 | 0 |
| 5 | 5 | 15 | 5 | 10 | 0 |

Never two clients for one croissant, never a negative stock.

**Experiment — number of workers** (question 4). 40 clients order 1 croissant (2 s) at the same moment; server
started with `--workers 10 / 20 / 40`:

| Workers | Last READY after | Orders ready after ~2 s | Threads of the server process while busy |
|---:|---:|---:|---:|
| 10 | 8.05 s | 10 | 54 |
| **20** (= logical processors) | 4.03 s | 20 | 64 |
| 40 | 2.02 s | 40 | 85 |

(54 = 1 main + 10 workers + 41 connection threads (40 clients + provider) + 2 threads of the Windows runtime.)

### Answers

**1. Which data is shared between threads in your server, and how is each of them protected?**
See the table in section 2.3. In short: the **stock** by `stock_mtx`; the **queue** and the **state of every
order** by `q_mtx` (with a condition variable for "queue not empty" and one for "an order was cancelled"); the
**sending side of every socket** by the connection's `send_mtx`; the **provider pointer** by `prov_mtx`; the
**order counter** is atomic; the **log** has its own mutex. The lifetime of a connection is protected by
`shared_ptr` reference counting. Locks are never nested in a way that could deadlock: the stock lock is never
held while taking another lock, and the queue lock is only nested with the log lock.

**2. Two clients order the last croissant at the same moment. Show, step by step, what could go wrong without
your protection.**
`take()` checks `stock[croissant] >= 1` and then does `stock[croissant] -= 1`. Without the lock, with 1
croissant left:
1. Thread A (client A) reads stock = 1, the check `1 >= 1` passes.
2. Thread B (client B) reads stock = 1, the check passes too (A has not subtracted yet).
3. A subtracts: writes 0, answers `ACCEPTED`.
4. B subtracts from the value it read: writes 0 (or −1, if it re-reads after A's write) and also answers
   `ACCEPTED`.

Two clients were promised the same croissant; the stock is 0 instead of −1 (a lost update) or becomes
negative. With the lock, the **check and the subtraction are one critical section**: B can only enter after A
has written 0, sees 0 and is refused with `REFUSED croissant left=0`. The table above shows it for 1, 2, 3 and
5 croissants with 10 extra clients.

**3. A worker tells a client that its order is ready while the thread of that client is reading from the same
connection. What must you take care of?**
* **Reading and writing at the same time is fine:** a TCP connection is full-duplex, and one thread blocked in
  `recv()` does not stop another thread from calling `send()` on the same socket.
* **Two writers must not mix their bytes:** the connection thread may be sending `MENU ...` while a worker sends
  `READY order=7`. One `send()` may send only part of a message, so the two could interleave
  (`MENU cof` `READY order=7\n` `fee=3...`). Every message goes through `send_line()`, which holds the
  connection's `send_mtx` for the whole loop of `send()` calls, so lines are always sent whole.
* **The socket must stay valid as long as somebody may send on it:** if the client disconnects, its thread must
  not `closesocket()` while a worker still holds the order — Windows could give the same socket handle to a
  new client, and the worker would send `READY` to a stranger. So the thread only calls `shutdown()`; the
  `Connection` object is held by `shared_ptr` by the thread and by every order, and its destructor closes the
  socket when the last one is gone. A send to a dead connection just fails (`alive = false`) and is logged
  `READY ..., but the client is gone`.
* **A slow reader must not block the worker forever:** sends have a 5 s timeout (`SO_SNDTIMEO`); if it expires
  the connection is dropped.

**4. Why one worker per CPU core? The workers spend their time waiting: what would happen with twice as many?**
One thread per logical processor is the rule for **CPU-bound** work: then every thread can run all the time,
and more threads would only wait for a core and add context switches. Here, however, a worker does not
compute: the preparation is a `wait_until()`, during which the thread sleeps and uses no CPU at all. So the
number of workers does not have to follow the cores, and twice as many workers simply prepare twice as many
orders at the same time — the experiment shows it: 40 orders take 8.05 s with 10 workers, 4.03 s with 20 and
2.02 s with 40. The price is small: one more sleeping thread each (stack memory and a kernel object);
21 more threads for 40 workers. In the model, the workers are the baristas of the shop — a fixed resource
— and the lab fixes their number to the number of cores; the queue is exactly what absorbs the extra
orders. If the preparation were real computation, twice as many workers would not be faster: the 20 logical
processors would be shared and each order would take about twice as long.

---

## 5. Task 3 — the provider

| Check | Result |
|---|---|
| client: `DELIVER coffee 20 croissant 10` | `ERROR only the provider can deliver` |
| second connection: `ROLE provider` | `ERROR another provider is already connected` |
| provider: `DELIVER coffee 20 croissant 10` | `DELIVERED coffee=64 tea=21 croissant=44` (was coffee 44, croissant 34) |
| a client order makes tea go 5 → 3 | the provider got `ALERT tea=3 (below 5)` **0.2 ms** later, without asking |
| coffee falls to 2 while no provider is connected | the provider connected and got `ALERT coffee=2 (below 5)` at once |
| 8 clients send 120 orders of 1 croissant **while** the provider sends 100 deliveries of 1 croissant | 44 + 100 − 114 accepted = **30**, stock = **30** |

### Answers

**1. How does your server know which connection is the provider?**
A connection says so with the message `ROLE provider` (the provider program sends it right after
`connect()`). The connection thread then, under `prov_mtx`, checks that no other live provider exists and
stores the connection in `provider_` (a `shared_ptr<Connection>`) and sets `is_provider` in the connection.
`DELIVER` is executed only if `is_provider` is set, otherwise `ERROR only the provider can deliver`. The server
does not use the IP address or port to decide, because they say nothing about the role (a provider can run on
any machine, and all test programs come from 127.0.0.1). When the provider disconnects, `provider_` is reset,
and the next `ROLE provider` is accepted.

**2. A delivery and an order change the stock at the same moment. Show that no change is lost.**
Both are read-modify-write operations on the same counter: an order does `stock -= q` (after the check), a
delivery does `stock += q`. Without a lock: stock = 10, the order reads 10, the delivery reads 10, the delivery
writes 30 (+20), the order writes 9 (−1) — the delivery of 20 is lost. In my server `take()` and
`add_delivery()` both hold `stock_mtx` for the whole read-check-write, so they run one after the other: either
10 → 9 → 29 or 10 → 30 → 29, the result is always 29. Measured: 120 orders and 100 deliveries sent at the same
time from 9 connections: initial 44 + 100 delivered − 114 accepted = 30, and the stock was exactly 30.

**3. Which thread sends the alert to the provider, and when?**
* **Provider connected:** the **connection thread of the client whose order made the product fall below 5**.
  Inside `take()` (under `stock_mtx`) it notes every product that went from ≥ 5 to < 5; right after it
  answered `ACCEPTED`, it reads `provider_` and sends `ALERT` on the provider's socket (under the provider's
  `send_mtx`, because the provider's own thread may be sending at the same moment). So the alert comes
  immediately — 0.2 ms after the order in the test — and the provider's thread, which is blocked in `recv()`
  waiting for the provider, is not involved.
* **Provider not connected:** the alert is logged as pending. When a provider says `ROLE provider`, its **own
  connection thread** sends an `ALERT` for every product that is below 5 at that moment.
  The provider pointer is set *before* the stock is read, and the order thread changes the stock *before*
  reading the pointer, so in a race at least one of the two sees the other and the alert is never lost (at
  worst it comes twice).

---

## 6. Task 4 — when things go wrong

| Situation | What the server did |
|---|---|
| client closed the connection 1 s into a 12 s order | `DISCONNECT: connection closed by the client`; the worker stopped at once (`CANCELLED order=168 while worker 15 was preparing it`, 1.001 s after `PREPARING`); stock back |
| client aborted (RST) with 40 orders queued / in preparation | 20 being prepared were stopped by their workers, 20 waiting in the queue were removed; stock back to 144 croissants |
| `coffee client` **process killed** 1 s after `ORDER tea 2` | `DISCONNECT: connection reset by peer (error 10054)`; order cancelled, stock back |
| the provider aborted its connection | `PROVIDER GONE, the shop goes on with the stock it has`; a client still orders (`ACCEPTED`) |
| the server process killed | the C++ client, the C++ provider and the Python client each printed `the server closed the connection; exiting` and ended with exit code 0 |

**Invalid input** — all on one connection; after each one, a second client asked `MENU`:

| Input | Answer | Other client served in |
|---|---|---:|
| `COFFEE PLEASE` | `ERROR unknown command 'COFFEE'; type HELP` | 0.2 ms |
| `ORDER` | `ERROR missing parameter: expected <product> <quantity> [...]` | 0.2 ms |
| `ORDER coffee` | `ERROR missing quantity for coffee` | 0.1 ms |
| `ORDER coffee lots` / `tea 0` / `tea -1` / `tea 99999999999999999999` | `ERROR quantity '...' for ... is not a positive number` | 0.1 ms |
| `MENU please` | `ERROR MENU takes no parameters` | 0.1 ms |
| `ROLE king` | `ERROR unknown role 'king' (provider or client)` | 0.1 ms |
| empty line | `ERROR empty message; type HELP` | 0.1 ms |
| 1000 bytes + `\n`; 5000 bytes without `\n` | `ERROR message too long (max 256 bytes); ignored up to the next newline` | 0.1 ms |
| 200 random bytes; `MENU\x00\xff` | `ERROR invalid bytes in message (only printable ASCII text is accepted)` | 0.1 ms |

After all of them the same connection still answered `MENU` normally. The server never crashed: every connection
thread has a `try/catch`, `recv`/`send` errors only end that connection, and failing to create a thread is logged.

### Answers

**1. How does your server notice that a client has disappeared? Which kind of disappearance does it notice at
once, and which one not?**
Every connection thread spends its time blocked in `recv()`, so it learns about the end of the connection from
the result of `recv()`:
* **The client closes the connection** (QUIT, closing the window, `close()`): its TCP sends **FIN**, `recv()`
  returns **0** → noticed **at once**.
* **The client process is killed:** the operating system of the client closes its sockets — it sends FIN, or
  **RST** if there was unread data — so `recv()` returns 0 or fails with `WSAECONNRESET` (10054) → also **at
  once** (seen in the test: `connection reset by peer (error 10054)`).
* **The network is gone** (cable unplugged, Wi-Fi off, the client computer loses power): **nothing** arrives,
  `recv()` just keeps waiting — this one is **not noticed at once**. The server finds out (a) when it sends
  something (`READY`) and TCP's retransmissions get no acknowledgement, or (b) by **TCP keep-alive**, which I
  enable on every accepted socket: after 10 s of silence the server's TCP sends a probe every 2 s; when the
  probes are not answered (10 probes on Windows, so ≈ 30 s), `recv()` fails with `WSAETIMEDOUT` and the
  connection is treated like any other disconnection.
* A client that is alive but **never reads** would block `send()` once its buffers are full; the 5 s
  `SO_SNDTIMEO` turns that into an error and the connection is dropped.

**2. A client disappears while a worker is preparing its order. How does the worker find out and stop, and how
do the products get back to the stock?**
The worker does not `sleep()` for the preparation time; it waits on a condition variable with a deadline:
`cancel_cv.wait_until(lock, now + time, [&]{ return order->cancel; })`. When the connection thread sees the
disconnection, it goes through the orders of its client under `q_mtx`:
* `Queued` → it removes the order from the queue, marks it `Cancelled` and gives its products back itself;
* `Preparing` → it sets `order->cancel = true` and calls `cancel_cv.notify_all()`;
* `Done` → nothing (the products were used).

The preparing worker wakes up, sees `cancel == true` before the deadline, marks the order `Cancelled`, releases
the queue lock, adds the products back to the stock under `stock_mtx`, logs `CANCELLED ... while worker N was
preparing it` and takes the next order. The waited time is lost: the products are back in the stock, and the
next order that takes them waits for the whole preparation again. Because the state of the order is changed only
under `q_mtx`, exactly one thread returns the products — never zero, never twice. Measured: cancelled 1.001 s
after `PREPARING` of a 12 s order; with 40 orders, 20 stopped by workers + 20 removed from the queue, stock
restored exactly.

**3. Why must the client receive and read the keyboard at the same time? How does yours do it?**
Because the server sends messages that are **not answers** to what the user just typed: `READY` comes seconds
later, `ALERT` comes whenever another client's order empties the stock, and the end of the connection can come
at any time. If the client read the socket only after the user pressed Enter, `READY` would stay unseen until
the next command, and a dead server would be noticed only when the user tries to send something. Both
`std::getline(std::cin)` and `recv()` block, so one thread cannot wait for both.
My client uses **two threads**: the main thread reads the keyboard and sends each line; a receiving thread
loops on `recv()`, cuts lines and prints each message immediately (`\r<< READY order=7`, then the prompt again;
an output mutex keeps the two threads' printing apart). When `recv()` returns 0 or an error, the receiving thread
prints `the server closed the connection; exiting` and ends the process — the main thread is blocked in
`getline` and cannot be woken portably. The Python client does the same with `threading`.

---

## 7. Bonus

* **Two languages:** server in C++, `client.py` in Python (plain `socket` module). Tested against the C++ server:
  menu, order, `READY` arriving while idle, error, quit, and ending when the server is killed (results in
  `results/test_report.md`).
* **Stock saved:** `coffee server 5000 --stock stock.txt` loads the stock from the file if it exists, otherwise
  starts with a random one; the file is rewritten (under `stock_mtx`) after every change. Test: delivery + order,
  server killed with no warning, started again → the same stock
  (`{'coffee': 28, 'tea': 25, 'croissant': 48}` before and after).
* **Two computers:** the server listens on `0.0.0.0` (all interfaces); on another computer:
  `coffee client <IP of the server> 5000` (allow the program in the Windows firewall).

---

## 8. Conclusion

* TCP carries a byte stream, so a protocol needs framing: here, lines ended by `\n`, a buffer per connection and
  a maximum length. The tests sent messages split into pieces, joined together and byte by byte; the server
  always saw exactly the messages that were sent.
* The server combines two patterns: **thread per connection** (each client is served by its own thread, so a
  slow or wrong client blocks only itself) and **producer–consumer** (connection threads put orders into one FIFO
  queue, a fixed pool of workers takes them). With 30 clients and 20 workers, 20 orders were ready after 2 s and
  10 after 4 s.
* Everything shared is protected, and the important part is that a **check and the change that depends on it
  happen in one critical section**: in 5 races for the last 1–5 croissants with 10 extra clients, exactly as many
  clients got one as there were croissants, and 220 simultaneous orders/deliveries lost no change.
* A connection can end at any moment; the server finds out through `recv()` (at once for close/kill, by
  keep-alive for a lost network), cancels the orders — removing queued ones and stopping the worker of the
  current one through a condition variable — and returns the products. One wrong client never affected the
  others (they were served in 0.1–0.2 ms during the invalid-input test).

---

## 9. Control questions

**1. What is the difference between the listening socket and the sockets returned by `accept`? How many of each
does your server have with five clients and the provider?**
The **listening socket** is bound to the server's port (`bind` to `0.0.0.0:5000`, then `listen`); it never sends
or receives data — it only holds the queue of incoming connections, and `accept()` takes one from it. Each
`accept()` returns a **new, connected socket** that represents one connection with one client (it has both
endpoints: server IP:5000 and client IP:port); all data with that client goes through it.
With five clients and the provider: **1** listening socket and **6** accepted sockets (5 + 1), all with local
port 5000. (Plus, while a client is reconnecting, a socket may briefly exist for a connection that has ended.)

**2. Why is one send not one receive? How does your protocol deal with it?**
TCP is a **byte stream**: it guarantees order and no loss, but does not keep the boundaries of `send()` calls.
The sender's TCP may join several small sends into one segment (Nagle's algorithm) or split a big one into many
segments (MSS ≈ 1460 bytes); the receiver gets whatever is already in its buffer at the moment of `recv()` — a
part of a message, exactly one, or several. Also, `send()` itself may send fewer bytes than asked.
My protocol ends every message with `\n` and both sides buffer the bytes until a `\n` arrives (section 3, question
1); on the sending side `send_all()` repeats `send()` until every byte is sent.

**3. What does it mean when receive returns 0? And when it fails because the connection was reset?**
* `recv()` returns **0**: the other side closed its sending direction in an orderly way (it sent **FIN**) — no
  more data will come. All data sent before was received. For my server: the client left; its orders are
  cancelled.
* `recv()` **fails with connection reset** (`WSAECONNRESET` / `ECONNRESET`): the other side sent **RST** — the
  connection was aborted, not closed: the process was killed with unread data, the program closed it with
  `SO_LINGER` 0, or the other computer rebooted and no longer knows the connection. Data in transit may be lost.
  For my server the result is the same — the client is gone, its orders are cancelled — but the log shows the
  difference (`connection closed by the client` vs `connection reset by peer (error 10054)`).

**4. Where in your server is a producer–consumer pattern? Name the producers, the consumers and the queue between
them.**
* **Producers:** the connection threads — each accepted `ORDER` becomes an `Order` pushed at the back of the queue.
* **Queue:** `std::deque<std::shared_ptr<Order>>` protected by `q_mtx`, with the condition variable `q_cv`
  (`notify_one` after each push). FIFO, so a free worker takes the oldest order.
* **Consumers:** the 20 worker threads — they `wait` on `q_cv` while the queue is empty, take the front order,
  prepare it, send `READY`.

The queue is unbounded, but its size is limited by the stock: an order can only enter after its products were
taken. (The accept loop is also a producer–consumer in a sense: the kernel queues incoming connections in the
listening socket's backlog, and `accept()` consumes them.)

**5. What does it cost when a thread waits for a client? What would change with 1000 clients?**
A thread blocked in `recv()` uses **no CPU**, but it costs memory and kernel resources: its stack (on Windows
1 MB of address space reserved, a few tens of KB actually committed; 8 MB of virtual space by default on Linux),
a kernel thread object, and scheduling bookkeeping; creating it costs tens of microseconds. In the experiment the
server had 54–85 threads for 40 clients with no problem.
With **1000 clients** there would be ≈ 1020 threads: ≈ 1 GB of reserved address space for stacks (fine on 64-bit,
a problem on 32-bit), more memory actually used, slower thread creation, and when many clients are active at
once, many context switches and cache misses. It still works, but it does not scale to tens of thousands. The
alternative is **I/O multiplexing**: a few threads that wait for *many* sockets at once with
`select`/`poll`/`epoll` (Linux) or I/O completion ports (Windows), plus non-blocking sockets — then a waiting
client costs only its socket and its buffer, not a thread.

**6. Explain step by step a race condition that could happen on your server without its locks.**
Example 1 — the last croissant: shown in Task 2, question 2 (two threads both pass the check, both subtract;
two clients get one croissant). Example 2 — a lost delivery (Task 3, question 2). Example 3 — the queue without
`q_mtx`, worker 1 and worker 2 waking for the same order:
1. The queue holds one order, #7.
2. Worker 1 reads `queue.front()` → #7.
3. Worker 2 reads `queue.front()` → also #7 (worker 1 has not popped it yet).
4. Worker 1 does `pop_front()`; worker 2 does `pop_front()` too — on a queue that now holds the *next* order, #8,
   or on an empty deque (undefined behaviour, a crash).

Order #7 is prepared twice and the client gets `READY` twice, while #8 is lost and its client waits forever.
Example 4 — cancellation without the order state under `q_mtx`: the client thread sees `Preparing` and sets
`cancel`, but the worker has just finished and marked it `Done` — then nobody returns the products, or both the
worker and the client thread return them and the stock grows out of nothing.

**7. What identifies one TCP connection? How can five clients on the same machine all be connected to the same
port of the server?**
A TCP connection is identified by the **4-tuple (source IP, source port, destination IP, destination port)**
(with the protocol, the 5-tuple). The server side is the same for all connections (`192.168.x.y:5000`), but every
client socket gets a different **ephemeral source port** from its OS when it calls `connect()`. So five clients on
the same machine are `127.0.0.1:49742 → :5555`, `127.0.0.1:49745 → :5555`, … — five different tuples, five
different connections, and the kernel delivers each incoming segment to the right accepted socket by looking at
the full tuple, not only at the port. That is why the server log identifies clients by `IP:port`.

---

## 10. Build and run

Source code: `coffee.cpp` (server, client, provider), `client.py` (Python client), `test_all.py` (tests).
Detailed instructions: `README.md`.

```
g++ -O2 -std=c++17 -static coffee.cpp -o coffee.exe -lws2_32      # Windows, MinGW-w64
g++ -O2 -std=c++17 -pthread coffee.cpp -o coffee                  # Linux (macOS: clang++ ...)

coffee.exe server 5000 [--stock stock.txt]
coffee.exe client   127.0.0.1 5000
coffee.exe provider 127.0.0.1 5000
python client.py client 127.0.0.1 5000

python test_all.py                                               # every scenario -> results/
```
