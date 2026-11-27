# Laboratory Work 3: A Local Network Chat

**Students:** Buliga Vladislav, Cojan Adrian — group FAF-243
**Course:** Network Programming (PR), Technical University of Moldova, FCIM
**Checked by:** Fiștic Cristofor, asist. univ.

---

## 1. Implementation

One program, `chat.py` (Python 3, `socket` module only; `cryptography` for AES-GCM). There is no server:
every running copy is a peer that sends and receives.

```
python3 chat.py <name> <port> <passphrase> [--broadcast] [--iface <ip>]
```

### 1.1 Sockets

| Socket | Bound to | Options | Receives | Sends |
|---|---|---|---|---|
| **group socket** | `0.0.0.0:<chat port>` — shared by every peer on the computer | `SO_REUSEADDR`, `SO_REUSEPORT`, `IP_ADD_MEMBERSHIP 239.255.42.99` | the general channel: `JOIN`, `HERE`, `LEAVE`, `MSG` | — |
| **peer socket** | `0.0.0.0:0` — a free port chosen by the OS, unique to this peer | `IP_MULTICAST_TTL 1`, `IP_MULTICAST_LOOP 1` (or `SO_BROADCAST`) | datagrams for this peer only: `WELCOME`, `TAKEN`, `PRIV` | **every** datagram of the peer |

Because every datagram is sent from the peer socket, the others learn its endpoint (IP, private port) from
`recvfrom` and use it to answer or to send a private message.

### 1.2 Threads

| Thread | Work |
|---|---|
| main | reads the keyboard, runs the commands |
| receiver | `select()` on both sockets → `recvfrom` → `parse` (validate) → `handle` |
| heartbeat | every 5 s sends `HERE` and removes the peers not heard from for 15 s |

The list of peers (`name → id, endpoint, last time heard`) is shared by the three threads and protected by
a lock. Messages are printed with `\r` before them, over the prompt, so they appear at once even while the
user is typing.

### 1.3 Messages

One message = one datagram of UTF-8 JSON, at most **1472 bytes**:
`{"app":"lanchat","v":1,"type":"MSG","name":"Ana","id":"9f3c…","seq":7,"text":"hello"}`.
`id` = 16 random hex digits chosen at start: it identifies the running copy (my own datagrams, two peers with
the same name). Types: `JOIN`, `WELCOME`, `TAKEN`, `HERE`, `LEAVE` (who is online), `MSG` (general),
`PRIV` (private, encrypted).

**Validation.** A datagram is dropped and logged (`DROP` + reason) if it is longer than 1472 bytes, not UTF-8
JSON, not `"app":"lanchat","v":1`, has a bad name/id/type or missing fields, a text longer than 500 characters,
a private message for somebody else, a ciphertext that does not decrypt, or a repeated private message.
Any unexpected error while handling one datagram is caught: the chat never stops because of it.

**Log** (`chat_<name>.log`), one line per datagram:
```
14:26:18.255 SEND 192.168.1.23:47631     PRIV       172 B
14:26:18.256 RECV 192.168.1.23:51022     MSG         98 B
14:26:20.858 DROP 192.168.1.40:42709     ?          200 B not JSON text
```

### 1.4 Encryption (Task 4)

* **Key:** `PBKDF2-HMAC-SHA256(passphrase, salt = "lanchat/v1/port=<port>", 200 000 iterations)` → 32 bytes.
* **Cipher:** **AES-256-GCM** (authenticated encryption). For every private message: a new random 12-byte nonce
  (`os.urandom`), ciphertext + 16-byte tag. The fields that stay in clear — sender, receiver, id, seq — are
  passed as *associated data*, so they are authenticated too.
* Only `PRIV` is encrypted; the general channel is not.

---

## 2. Tests

`python3 test_all.py` starts several peers on one computer, types into them and checks what they show
(`results/test_report.md`). All 22 checks pass:

* general channel: the author and two others each show a message exactly once; diacritics; 501 characters refused;
* the new peer knows who is online ≈ 1.1 s after start; `joined`/`left` shown; `/users`;
* a duplicate name is refused; two peers with the same name started at the same moment → exactly one joins;
* a private message reaches only its receiver — not a third peer on the same computer and port;
  a message to a name not online → `! Nobody is not online`;
* a peer with a wrong passphrase cannot read a private message (`DROP … cannot decrypt`);
* random bytes, JSON of another program, 600 characters, unknown type, 3000 bytes, forged ciphertext — all dropped
  and logged, nothing shown, the chat keeps working;
* a killed peer is shown as gone after ≈ 15–20 s.

---

## 3. Task 1 — the general channel

**1. Why is the socket bound to 0.0.0.0, and not to its IP or to 127.0.0.1?**
`0.0.0.0` means "every address of this computer": the socket receives datagrams that arrive on any interface,
whatever their destination address. The general channel is addressed to a **multicast group** (or
`255.255.255.255`), not to the computer's IP; a socket bound to the IP of the computer would not receive
them (on Linux and macOS a socket bound to a unicast address gets only datagrams sent to that address).
`127.0.0.1` exists only inside the computer, so peers on other computers could never reach it. And the IP may
change (DHCP, another network) while `0.0.0.0` always works.

**2. How can several peers on the same computer bind the same port? Which of them receive a general message?**
With `SO_REUSEADDR` and `SO_REUSEPORT` set before `bind`, the OS allows several sockets on the same address and
port. A **broadcast or multicast** datagram is delivered to **every** socket bound to that port (each gets its
own copy), so every peer on the computer receives the general channel. A **unicast** datagram to that port
reaches only **one** of them — which is why private messages use the peer's own port (Task 3).

**3. Your own message comes back to you. How does your chat recognise it?**
Multicast loopback (`IP_MULTICAST_LOOP`) sends the group datagram also to the sockets on our computer, our own
included. Every datagram carries the random `id` of its peer: if `id == my_id` it is mine. A general message
is **shown only when it comes back** — not when it is typed — so the author sees it once, exactly like the
others; the pair `(id, seq)` is remembered, so a second copy would not be shown again. My own `JOIN`, `HERE` and
`LEAVE` are ignored.

**4. Why at most 500 characters? What would happen to a message of 100 000 characters?**
A message must fit in one datagram, and a datagram should stay below 1472 bytes (Ethernet MTU 1500 − 20 IP − 8
UDP) so that it is not fragmented. 500 characters are ≤ 1000–2000 bytes in UTF-8 plus the JSON fields; our
limit refuses anything above 1472 bytes. 100 000 characters (≥ 100 KB) do not fit even in the largest possible
UDP datagram (65 507 bytes): `sendto` fails with "Message too long". Even ~60 KB would be cut by IP into ~40
fragments; losing one loses the whole datagram, and many networks drop fragments. A longer text would have to be
split into several messages and put back together — which UDP does not do for us.

## 4. Task 2 — who is online

**1. How does a new peer learn who is already online, and how long does it take?**
It sends one `JOIN` to the group. Every peer that receives it adds the new peer and answers **at once** with
`WELCOME`, sent only to the new peer's endpoint. The answers arrive within milliseconds; the new peer collects
them for `JOIN_WAIT = 1 s` (to be sure everybody had time) and then shows the list — measured: **1.1 s**.

**2. The process of a peer is killed. How and when do the others notice? Why not at once, like a TCP server?**
A killed process sends no `LEAVE`. The others notice by **silence**: every peer sends `HERE` every 5 s and
remembers when it last heard from each peer; the heartbeat thread, every 5 s, removes those not heard from for
15 s. So it takes 15–20 s (measured 19.6 s). UDP has **no connection**: nothing is open between the peers, so
when a process dies nobody is told — there is no FIN or RST as in TCP, where the OS of the dead process closes
the connection and the server's `recv` returns 0 or an error at once. With UDP, silence could also be a lost
datagram or a slow network, so only a timeout can decide.

**3. Two peers start with the same name at the same moment. What happens?**
Both send `JOIN` and wait one second. Each receives the other's `JOIN` with its own name. The tie is broken by
the random `id`: the **smaller id keeps the name**; the peer with the bigger id gives up, and the winner also
sends it `TAKEN`. The loser prints "The name … is already used" and does not join (tested: exactly one of two
joins). If the `JOIN`s were lost and both joined, the first `HERE` with the same name and another id resolves it
the same way: the bigger id leaves.

## 5. Task 3 — private messages

**1. Several peers on one computer share the port of the chat. How does a private message reach the right one?**
It is **not** sent to the shared port — a unicast datagram to a shared port reaches only one socket, chosen by
the OS. Each peer has a second socket on a port of its own, chosen by the OS, so its endpoint (IP, port) is
unique. All its datagrams are sent from that socket, so the others learn this endpoint from `recvfrom` and keep it
in the list of peers. `/msg Ion …` is sent to Ion's endpoint, and only Ion's socket receives it (tested: a third
peer on the same computer did not receive anything).

**2. Why is a private message not sent to everybody, with the name of its receiver inside?**
Then every peer — and every computer in the network for a broadcast — would receive it, and anybody could read
it by changing one line of the program or with Wireshark: the receiver's name inside does not hide anything.
It would also cost every peer a datagram that is not for it. One unicast datagram reaches only the receiver.
(Since Task 4 the content is encrypted too, but sending it only to the receiver still hides who talks to whom from
the other peers.)

**3. What happens to a private message sent to a peer that left a second ago?**
If it left with `/quit`, its `LEAVE` already removed it from the list: the sender gets `! Ion is not online` and
nothing is sent. If it was killed, it stays in the list for up to 15–20 s: the datagram is sent to its endpoint,
where no socket listens any more, and is **lost silently** (the computer may answer "ICMP port unreachable",
which an unconnected UDP socket does not report). The sender believes it was sent: UDP gives no confirmation.

**4. UDP can lose a private message. How could the sender know that it arrived, and what would it do when it did
not?**
With **acknowledgements**: the receiver answers every `PRIV` with `ACK seq` (to the sender's endpoint). The sender
keeps each message until its ACK arrives; if none arrives within e.g. 1 s, it sends it again, up to e.g. 3–5
times, and then tells the user "not delivered". The receiver recognises a repeated message by `(id, seq)` (our
chat already does) and shows it once but acknowledges it again. Our chat does not do this.

## 6. Task 4 — secure private messages

**1. Why is the key derived with a key-derivation function, and not taken from the bytes of the passphrase?**
AES-256 needs exactly 32 random-looking bytes; a passphrase has any length and little randomness (words from a
dictionary). A KDF turns it into a key of the right length whose bytes all depend on the whole passphrase, and it
is **slow on purpose**: PBKDF2 with 200 000 iterations makes every guess of an attacker who captured messages
200 000 times more expensive, so trying a dictionary of passphrases becomes impractical. The salt (app name +
port) makes the key different from the same passphrase in another program/chat; it is fixed, not random, because
without a server all peers must compute the same key on their own.

**2. Which algorithm encrypts your messages? Why must its nonce never be used twice with the same key, and where
do yours come from?**
**AES-256-GCM**. GCM encrypts by XOR-ing the text with a keystream made from (key, nonce). With the same nonce
twice, both messages get the same keystream: XOR-ing the two ciphertexts gives the XOR of the two texts, from
which they can be recovered, and the authentication key leaks, so messages could be forged. Our nonce is
**12 random bytes from `os.urandom`** (the OS's cryptographic random generator), new for every message; a
repetition is practically impossible for the number of messages of a chat.

**3. Every member knows the passphrase. Who can read a private message between Ana and Ion? What would be needed
so that only the two of them can?**
**Every member of the chat** who captures the datagram (on Wi-Fi this is easy): they all have the same key. For
only Ana and Ion, they need a key that only they know: a key exchange between the two, e.g. **Diffie–Hellman
(X25519)**, each with a key pair, deriving a shared secret that the others cannot compute — plus a way to check
the other's public key (fingerprint, signatures), otherwise a member in the middle could pretend to be Ion.
That is end-to-end encryption.

**4. Can somebody without the passphrase change an encrypted message without the receiver noticing? What protects
against it?**
**No.** GCM adds a 16-byte authentication **tag** computed with the key over the ciphertext and the associated data
(sender, receiver, id, seq). Any changed bit makes `decrypt` fail with `InvalidTag`, and the datagram is dropped
(tested with a forged ciphertext). Changing the sender's name in clear fails the same way. Resending an old
datagram unchanged (replay) is caught by remembering `(id, seq)`.

## 7. Control questions

**1. Which promises of TCP does UDP not make? Which did your chat rebuild, and which did it do without?**
UDP gives no connection (no handshake, nobody knows if the other side is there), no reliable delivery (no ACK,
no retransmission), no order, no protection against duplicates, no flow or congestion control. It keeps message
boundaries and has a checksum. **Rebuilt:** "who is there" instead of a connection (`JOIN`/`WELCOME`, heartbeat,
`LEAVE`, 15 s timeout), duplicate detection with `(id, seq)`, and — with GCM — integrity against changes.
**Done without:** acknowledgements and retransmission, ordering, flow and congestion control: a lost chat message
is lost.

**2. Why is one sendto always one recvfrom with UDP, while one send is not one receive with TCP? Why did your chat
need no delimiter and no length prefix?**
UDP sends **datagrams**: each `sendto` becomes one datagram that arrives whole or not at all, and one `recvfrom`
returns exactly one datagram (our buffer is 65 535 bytes, so it is never cut). TCP is a **byte stream**: the OS can
join or split what was sent. So in our chat one datagram = one JSON message, and the boundaries are kept by UDP
itself; no `\n` or length prefix is needed.

**3. How big can a UDP datagram be? Why should it stay below about 1 400 bytes on a real network?**
At most 65 535 bytes of IP packet → **65 507 bytes** of data in IPv4 (65 535 − 20 IP − 8 UDP). On Ethernet a frame
carries 1500 bytes of IP, i.e. 1472 of UDP data; anything larger is **fragmented** by IP. If one fragment is lost,
the whole datagram is lost; firewalls and NATs often drop fragments; tunnels (VPN, PPPoE) have smaller MTUs. Staying
below ~1400 bytes keeps every datagram in one packet on almost any path. Our limit is 1472 bytes.

**4. What is the difference between broadcast and multicast? Which one does your chat use, and what would change
with the other?**
A **broadcast** goes to every host of the local network (`255.255.255.255`); every computer receives it and its OS
processes it, even with no program interested; it does not cross routers and exists only in IPv4. A **multicast**
goes to a group address (224.0.0.0/4); only hosts that joined the group (`IP_ADD_MEMBERSHIP`, IGMP) receive it,
switches with IGMP snooping deliver it only to them, it can cross routers if the TTL allows, and it exists in IPv6.
Our chat uses **multicast 239.255.42.99 with TTL 1** by default and broadcast with `--broadcast`. With broadcast:
no group to join, `SO_BROADCAST` is needed to send, and every computer of the network receives the chat's datagrams;
some Wi-Fi networks let one through and block the other, which is why both modes exist.

**5. How many sockets does your chat use? To which address and port is each of them bound, and why?**
**Two** per peer. The **group socket** on `0.0.0.0:<chat port>`, shared with `SO_REUSEADDR/SO_REUSEPORT` and joined
to the multicast group: all peers must listen on the same port to receive the general channel, on every interface.
The **peer socket** on `0.0.0.0:0` (a free port chosen by the OS): its endpoint is unique, so a unicast datagram
(answer to `JOIN`, private message) reaches exactly this peer; every datagram is sent from it, so the others learn
the endpoint.

**6. What does the UDP checksum protect against? Why is it not enough against somebody who changes datagrams on
purpose?**
The 16-bit checksum over the header, the data and the IP addresses detects **accidental** corruption (bits flipped
by noise or a faulty device); a datagram with a wrong checksum is discarded by the OS. It uses no secret: anybody
who changes a datagram on purpose just computes the new checksum. Against deliberate changes you need a check that
requires a secret key — a MAC or authenticated encryption, like the GCM tag of our private messages.

---

## 8. Build and run

See `README.md`. In short:
```
pip3 install cryptography
python3 chat.py Ana 5000 our-secret            # each peer in its own terminal / computer
python3 test_all.py                            # automatic checks
```
