# Lab 3 — A Local Network Chat

Buliga Vladislav, Cojan Adrian — FAF-243. Language: **Python 3** (3.9 or newer), plain `socket` module
(UDP: `socket`, `setsockopt`, `bind`, `sendto`, `recvfrom`, `close`). No server: every copy is a peer.

## Install

```
pip3 install cryptography        # AES-GCM for the private messages (Task 4)
```

## Run

All the peers of one chat use the same port and the same passphrase:

```
python3 chat.py Ana   5000 our-secret
python3 chat.py Ion   5000 our-secret        # another terminal, or another computer in the network
python3 chat.py Maria 5000 our-secret
```

Options:

| Option | When |
|---|---|
| `--broadcast` | the general channel goes as a broadcast to `255.255.255.255` instead of multicast `239.255.42.99` (all peers of a chat must use the same mode) |
| `--iface <ip>` | the computer has several networks (Wi-Fi + Ethernet + VPN): the IP of the one to use for multicast. With **no network at all**, `--iface 127.0.0.1` makes the chat work between peers on the same computer |

Between two computers: connect both to the same network (if the Wi-Fi does not let broadcast/multicast through,
use the hotspot of a phone). On macOS allow Python in the firewall if asked.

## Commands

| Typed | Effect |
|---|---|
| `text` | message for everybody: `[general] Ana: text` |
| `/msg Ion text` | private, encrypted message for Ion only: `[private] Ana: text` |
| `/users` | who is online, with endpoints |
| `/help` | list of commands |
| `/quit` | leave the chat (Ctrl+C / Ctrl+D also say goodbye) |

Each peer writes `chat_<name>.log`: one line per datagram sent, received or dropped
(time, direction, endpoint, kind, size, reason for a drop).

## Datagrams (JSON, UTF-8, one message = one datagram, at most 1472 bytes)

Every datagram has `{"app":"lanchat","v":1,"type":...,"name":...,"id":...}`; `id` is 16 random hex digits
chosen at start (it tells apart two peers with the same name, and my own datagrams from others).

| type | sent to | extra fields | meaning |
|---|---|---|---|
| `JOIN` | group | — | I start; who is there? |
| `WELCOME` | the new peer only | — | answer to JOIN: I am online |
| `TAKEN` | the new peer only | — | your name is mine |
| `HERE` | group, every 5 s | — | I am still here |
| `LEAVE` | group | — | /quit |
| `MSG` | group | `seq`, `text` | general channel |
| `PRIV` | the receiver only | `to`, `seq`, `nonce`, `ct` | private message, AES-256-GCM |

## Automatic tests

```
python3 test_all.py              # ~45 s; starts 3-6 peers on this computer
python3 test_all.py --broadcast  # the same in broadcast mode
```

It writes `results/test_report.md` and the logs of the peers in `results/`.
