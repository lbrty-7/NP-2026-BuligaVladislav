# Lab 2 — A Coffee Shop Server

Language: **C++17**, plain socket API (Winsock 2 on Windows, BSD sockets on Linux/macOS) and `std::thread`.
Bonus client in **Python 3** (`socket` module only).

## Build

| OS | Command |
|---|---|
| Windows (MinGW-w64) | `g++ -O2 -std=c++17 -static coffee.cpp -o coffee.exe -lws2_32` |
| Windows (MSVC, Developer Prompt) | `cl /O2 /std:c++17 /EHsc coffee.cpp ws2_32.lib` |
| Linux | `g++ -O2 -std=c++17 -pthread coffee.cpp -o coffee` |
| macOS | `clang++ -O2 -std=c++17 -pthread coffee.cpp -o coffee` |

## Run

One program, three roles (on Linux/macOS write `./coffee` instead of `coffee.exe`):

```
coffee.exe server 5000                          # workers = logical processors, random stock 10..50
coffee.exe server 5000 --stock stock.txt        # bonus: stock saved in stock.txt, kept after a restart
coffee.exe client   127.0.0.1 5000              # interactive client
coffee.exe provider 127.0.0.1 5000              # interactive provider (says ROLE provider by itself)
python client.py client   127.0.0.1 5000        # bonus: the same client written in Python
python client.py provider 127.0.0.1 5000
```

From another computer in the same network use the server's IP address (`ipconfig` / `ip a`) instead of
`127.0.0.1`; the server listens on all interfaces. On Windows allow `coffee.exe` in the firewall the first time.

`--workers N` exists only for the experiment in the report; by default the server creates one worker per
logical processor.

## Commands (one line each, case of the command does not matter)

| Command | Answer |
|---|---|
| `MENU` | `MENU coffee=23 tea=40 croissant=12 \| time: coffee 4s, tea 3s, croissant 2s` |
| `ORDER croissant 2 tea 1 coffee 1` | `ACCEPTED order=7 time=11s`, later `READY order=7` — or `REFUSED croissant left=1` |
| `ROLE provider` / `ROLE client` | `OK role=provider` |
| `DELIVER coffee 20 croissant 10` | `DELIVERED coffee=43 tea=40 croissant=22` (provider only) |
| `HELP` / `QUIT` | list of commands / `BYE` |
| anything wrong | `ERROR <reason>` |
| — (sent by the server on its own) | `ALERT croissant=4 (below 5)` to the provider |

## Run all the tests (recommended)

Requires only Python 3 (no packages).

```
python test_all.py              # starts the server on ports 5555..5558 itself, ~1 minute
```

It writes `results/test_report.md` (every check, PASS/FAIL, measured times) and `results/server_log*.txt`
(the server log during the tests).

For the defense, open one server and several client/provider windows by hand. To show more clients than
workers quickly, start the server with `--workers 2`, or run `test_all.py`.
