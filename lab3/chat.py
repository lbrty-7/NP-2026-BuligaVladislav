#!/usr/bin/env python3
"""
Laboratory Work 3: A Local Network Chat (UDP, peer-to-peer, no server)
Author: Buliga Vladislav, FAF-243

    python3 chat.py <name> <port> <passphrase> [--broadcast] [--iface <ip>]

    <name>        your name in the chat (letters, digits, _ and -, at most 20)
    <port>        the port of the chat; all the peers of one chat use the same port
    <passphrase>  shared secret; the key for private messages is derived from it
    --broadcast   general channel as broadcast (255.255.255.255) instead of multicast
    --iface <ip>  the IP address of the network interface to use for multicast
                  (only needed when the computer has several networks)

Commands:  text | /msg <name> <text> | /users | /help | /quit

Only the plain socket API is used: socket, setsockopt, bind, sendto, recvfrom, close.
"""

import base64
import hashlib
import json
import os
import re
import select
import socket
import sys
import threading
import time
from datetime import datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# ---------------------------------------------------------------------------
# Settings (the teacher may ask to change one of them at the defense)
# ---------------------------------------------------------------------------

APP = "lanchat"                  # every datagram of our chat carries "app": "lanchat"
VERSION = 1
GROUP = "239.255.42.99"          # multicast group of the general channel (local scope)
MAX_TEXT = 500                   # characters in one message
MAX_DATAGRAM = 1472              # bytes: 1500 (Ethernet MTU) - 20 (IP) - 8 (UDP) -> no fragmentation
HEARTBEAT_EVERY = 5              # seconds between "I am still here" messages
GONE_AFTER = 15                  # seconds of silence after which a peer is considered gone
JOIN_WAIT = 1.0                  # seconds to collect the answers after joining
KDF_ITERATIONS = 200_000         # PBKDF2 iterations

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")
ID_RE = re.compile(r"^[0-9a-f]{16}$")


def now_str():
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


# ---------------------------------------------------------------------------
# Output: messages from other peers appear at once, even while the user types
# ---------------------------------------------------------------------------

out_lock = threading.Lock()


def show(text):
    with out_lock:
        # '\r' goes back to the start of the line, over the prompt "> "
        sys.stdout.write("\r" + text + "\n> ")
        sys.stdout.flush()


# ---------------------------------------------------------------------------
# Log file: one line for every datagram sent, received or dropped
# ---------------------------------------------------------------------------

class Log:
    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8", buffering=1)
        self.lock = threading.Lock()

    def write(self, direction, endpoint, kind, size, note=""):
        ep = "%s:%d" % endpoint if isinstance(endpoint, tuple) else str(endpoint)
        line = "%s %-4s %-21s %-8s %5d B %s" % (now_str(), direction, ep, kind, size, note)
        with self.lock:
            self.f.write(line.rstrip() + "\n")


class Drop(Exception):
    """A datagram that is not a valid message of the chat."""


# ---------------------------------------------------------------------------
# Encryption of private messages (Task 4)
# ---------------------------------------------------------------------------

def derive_key(passphrase, port):
    # PBKDF2-HMAC-SHA256: slow on purpose, so guessing the passphrase is expensive.
    # All the peers must get the same key without talking to each other, so the salt
    # is fixed for the chat (name of the app + port) instead of random.
    salt = ("%s/v%d/port=%d" % (APP, VERSION, port)).encode()
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, KDF_ITERATIONS, dklen=32)


def b64(data):
    return base64.b64encode(data).decode("ascii")


# ---------------------------------------------------------------------------
# The peer
# ---------------------------------------------------------------------------

class Chat:
    def __init__(self, name, port, passphrase, broadcast=False, iface=None):
        self.name = name
        self.port = port
        self.broadcast = broadcast
        self.iface = iface
        self.my_id = os.urandom(8).hex()          # tells my datagrams apart from others with the same name
        self.aes = AESGCM(derive_key(passphrase, port))
        self.log = Log("chat_%s.log" % name)

        self.peers = {}                           # name -> {"id", "addr", "last"}
        self.lock = threading.Lock()              # protects self.peers (receiver, heartbeat and main thread)
        self.seq = 0                              # number of my messages (general + private)
        self.seen = set()                         # (id, seq) of general messages already shown
        self.joined = False
        self.name_taken = threading.Event()
        self.running = True

        self.group_sock, self.peer_sock = self.open_sockets()
        self.general_dest = ("255.255.255.255" if broadcast else GROUP, port)

    # ---- sockets ------------------------------------------------------------

    def open_sockets(self):
        # Socket 1: the general channel. Bound to the port of the chat on ALL addresses
        # (0.0.0.0), and shared by every peer on this computer (SO_REUSEADDR/SO_REUSEPORT),
        # so that each of them receives every broadcast / multicast datagram.
        g = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        g.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            g.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        g.bind(("0.0.0.0", self.port))
        if not self.broadcast:
            iface = socket.inet_aton(self.iface or "0.0.0.0")
            mreq = socket.inet_aton(GROUP) + iface
            g.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)

        # Socket 2: this peer only. Bound to a free port chosen by the OS, so its endpoint
        # (IP, port) is unique even with several peers on one computer. Every datagram is
        # SENT from it (so the others learn this endpoint from recvfrom), and private
        # messages and answers to JOIN are RECEIVED on it.
        p = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        p.bind(("0.0.0.0", 0))
        if self.broadcast:
            p.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        else:
            p.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)    # stay in the local network
            p.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)   # peers on this computer too
            if self.iface:
                p.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.iface))
        return g, p

    # ---- sending ------------------------------------------------------------

    def make(self, kind, **fields):
        msg = {"app": APP, "v": VERSION, "type": kind, "name": self.name, "id": self.my_id}
        msg.update(fields)
        return json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def send(self, data, addr, kind):
        if len(data) > MAX_DATAGRAM:
            raise ValueError("message too long for one datagram (%d bytes, max %d)" % (len(data), MAX_DATAGRAM))
        try:
            self.peer_sock.sendto(data, addr)
            self.log.write("SEND", addr, kind, len(data))
        except OSError as e:
            self.log.write("ERR", addr, kind, len(data), "sendto failed: %s" % e)
            raise

    def send_general(self, kind, **fields):
        self.send(self.make(kind, **fields), self.general_dest, kind)

    def next_seq(self):
        self.seq += 1
        return self.seq

    # ---- receiving ----------------------------------------------------------

    def receive_loop(self):
        socks = [self.group_sock, self.peer_sock]
        while self.running:
            try:
                ready, _, _ = select.select(socks, [], [], 0.5)
            except (OSError, ValueError):
                return                                   # sockets closed: /quit
            for s in ready:
                try:
                    data, addr = s.recvfrom(65535)
                except OSError as e:
                    # e.g. "port unreachable" reported for an earlier private message
                    self.log.write("ERR", "-", "-", 0, "recvfrom: %s" % e)
                    continue
                try:
                    msg = self.parse(data)
                except Drop as d:
                    self.log.write("DROP", addr, "?", len(data), str(d))
                    continue
                own = msg["id"] == self.my_id
                self.log.write("RECV", addr, msg["type"], len(data), "(own)" if own else "")
                try:
                    self.handle(msg, addr, own)
                except Drop as d:
                    self.log.write("DROP", addr, msg["type"], len(data), str(d))
                except Exception as e:                 # never let one datagram stop the chat
                    self.log.write("DROP", addr, msg["type"], len(data), "error: %r" % e)

    def parse(self, data):
        """Checks that the datagram is a message of our chat; raises Drop otherwise."""
        if len(data) > MAX_DATAGRAM:
            raise Drop("too long (%d bytes)" % len(data))
        try:
            msg = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise Drop("not JSON text")
        if not isinstance(msg, dict) or msg.get("app") != APP or msg.get("v") != VERSION:
            raise Drop("not a message of this chat")
        kind, name, pid = msg.get("type"), msg.get("name"), msg.get("id")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise Drop("bad name")
        if not isinstance(pid, str) or not ID_RE.match(pid):
            raise Drop("bad id")
        if kind in ("JOIN", "WELCOME", "HERE", "LEAVE", "TAKEN"):
            return msg
        if kind == "MSG":
            if not isinstance(msg.get("seq"), int) or not isinstance(msg.get("text"), str):
                raise Drop("MSG without seq/text")
            if len(msg["text"]) > MAX_TEXT:
                raise Drop("text longer than %d characters" % MAX_TEXT)
            return msg
        if kind == "PRIV":
            for f in ("to", "nonce", "ct"):
                if not isinstance(msg.get(f), str):
                    raise Drop("PRIV without %s" % f)
            if not isinstance(msg.get("seq"), int):
                raise Drop("PRIV without seq")
            return msg
        raise Drop("unknown type %r" % kind)

    # ---- one message ----------------------------------------------------------

    def handle(self, msg, addr, own):
        kind, name, pid = msg["type"], msg["name"], msg["id"]

        if kind == "MSG":                                # general channel (my own too, once)
            key = (pid, msg["seq"])
            if key in self.seen:
                return
            self.seen.add(key)
            show("[general] %s: %s" % (name, msg["text"]))
            if not own:
                self.touch(name, pid, addr, announce=True)
            return

        if own:
            return                                       # my own JOIN / HERE / LEAVE came back

        if kind == "JOIN":
            if name == self.name:                        # somebody wants my name
                if self.joined or pid > self.my_id:      # already mine, or I win the tie
                    self.send(self.make("TAKEN"), addr, "TAKEN")
                else:
                    self.name_taken.set()                # same moment and the other one wins
                return
            if self.known_other(name, pid):
                return                                   # the owner of that name answers it
            self.touch(name, pid, addr, announce=True)
            self.send(self.make("WELCOME"), addr, "WELCOME")   # answer at once, to it only
            return

        if kind == "TAKEN":
            if not self.joined:
                self.name_taken.set()
            return

        if kind in ("WELCOME", "HERE"):
            if name == self.name:                        # two peers ended up with one name
                if not self.joined or pid < self.my_id:
                    self.name_taken.set()
                    if self.joined:
                        show("! the name %s is used by another peer; leaving" % self.name)
                        self.leave()
                        os._exit(1)
                return
            if self.known_other(name, pid):
                return
            self.touch(name, pid, addr, announce=(kind == "HERE"))
            return

        if kind == "LEAVE":
            with self.lock:
                p = self.peers.get(name)
                if p and p["id"] == pid:
                    del self.peers[name]
                else:
                    return
            show("* %s left the chat" % name)
            return

        if kind == "PRIV":
            if msg["to"] != self.name:
                raise Drop("private message for %s, not for me" % msg["to"])
            try:
                text = self.aes.decrypt(base64.b64decode(msg["nonce"]), base64.b64decode(msg["ct"]),
                                        self.aad(name, msg["to"], pid, msg["seq"])).decode("utf-8")
            except (InvalidTag, ValueError):
                raise Drop("cannot decrypt (wrong passphrase or changed on the way)")
            if len(text) > MAX_TEXT:
                raise Drop("text longer than %d characters" % MAX_TEXT)
            if ("PRIV", pid, msg["seq"]) in self.seen:   # the same datagram sent again (replay)
                raise Drop("duplicate private message (replay)")
            self.seen.add(("PRIV", pid, msg["seq"]))
            self.touch(name, pid, addr, announce=True)
            show("[private] %s: %s" % (name, text))

    def known_other(self, name, pid):
        """True when this name is online with another id (somebody else owns it)."""
        with self.lock:
            p = self.peers.get(name)
            return p is not None and p["id"] != pid

    def touch(self, name, pid, addr, announce):
        """Adds the peer or refreshes the time it was last heard from."""
        with self.lock:
            new = name not in self.peers
            self.peers[name] = {"id": pid, "addr": addr, "last": time.time()}
        if new and announce and self.joined:
            show("* %s joined the chat" % name)

    # ---- heartbeat and timeouts (Task 2) --------------------------------------

    def heartbeat_loop(self):
        while self.running:
            time.sleep(HEARTBEAT_EVERY)
            if not self.running:
                return
            try:
                self.send_general("HERE")
            except (OSError, ValueError):
                pass
            limit = time.time() - GONE_AFTER
            with self.lock:
                gone = [n for n, p in self.peers.items() if p["last"] < limit]
                for n in gone:
                    del self.peers[n]
            for n in gone:
                show("* %s left the chat (not heard from for %d s)" % (n, GONE_AFTER))

    # ---- private messages (Tasks 3 and 4) ------------------------------------

    @staticmethod
    def aad(sender, receiver, pid, seq):
        # Authenticated but not encrypted: whoever changes the sender, receiver or number
        # of the message makes decryption fail.
        return ("%s|%s|%s|%d" % (sender, receiver, pid, seq)).encode("utf-8")

    def send_private(self, to, text):
        with self.lock:
            p = self.peers.get(to)
            addr = p["addr"] if p else None
        if addr is None:
            show("! %s is not online (see /users)" % to)
            return
        seq = self.next_seq()
        nonce = os.urandom(12)                           # 96 random bits, new for every message
        ct = self.aes.encrypt(nonce, text.encode("utf-8"), self.aad(self.name, to, self.my_id, seq))
        self.send(self.make("PRIV", to=to, seq=seq, nonce=b64(nonce), ct=b64(ct)), addr, "PRIV")
        show("[private] %s -> %s: %s" % (self.name, to, text))

    # ---- start, commands, end -------------------------------------------------

    def join(self):
        threading.Thread(target=self.receive_loop, daemon=True).start()
        self.send_general("JOIN")
        if self.name_taken.wait(JOIN_WAIT):              # answers arrive within this second
            print("The name %s is already used in this chat. Choose another one." % self.name)
            self.close()
            return False
        self.joined = True
        threading.Thread(target=self.heartbeat_loop, daemon=True).start()
        with self.lock:
            others = sorted(self.peers)
        print("* You joined the chat as %s. Online: %s" % (self.name, ", ".join([self.name] + others)))
        return True

    def users(self):
        lines = ["Online:"]
        mine = self.peer_sock.getsockname()[1]
        lines.append("  %-20s (you, private port %d)" % (self.name, mine))
        with self.lock:
            for n in sorted(self.peers):
                p = self.peers[n]
                lines.append("  %-20s %s:%d  last heard %.0f s ago" % (n, p["addr"][0], p["addr"][1], time.time() - p["last"]))
        show("\n".join(lines))

    def command(self, line):
        """Returns False when the user leaves."""
        try:
            if not line.startswith("/"):
                if len(line) > MAX_TEXT:
                    show("! a message has at most %d characters (this one has %d)" % (MAX_TEXT, len(line)))
                else:
                    self.send_general("MSG", seq=self.next_seq(), text=line)
                return True
            parts = line.split(" ", 2)
            cmd = parts[0].lower()
            if cmd == "/quit":
                return False
            if cmd == "/users":
                self.users()
            elif cmd == "/msg":
                if len(parts) < 3 or not parts[2].strip():
                    show("! usage: /msg <name> <text>")
                elif len(parts[2]) > MAX_TEXT:
                    show("! a message has at most %d characters" % MAX_TEXT)
                else:
                    self.send_private(parts[1], parts[2])
            elif cmd == "/help":
                show("text | /msg <name> <text> | /users | /quit")
            else:
                show("! unknown command %s (try /help)" % parts[0])
        except (OSError, ValueError) as e:
            show("! could not send: %s" % e)
        return True

    def leave(self):
        try:
            self.send_general("LEAVE")
        except (OSError, ValueError):
            pass

    def close(self):
        self.running = False
        for s in (self.group_sock, self.peer_sock):
            try:
                s.close()
            except OSError:
                pass


def main():
    args = sys.argv[1:]
    broadcast = "--broadcast" in args
    if broadcast:
        args.remove("--broadcast")
    iface = None
    if "--iface" in args:
        i = args.index("--iface")
        if i + 1 >= len(args):
            sys.exit(__doc__)
        iface = args[i + 1]
        del args[i:i + 2]
    if len(args) != 3 or not args[1].isdigit() or not 1 <= int(args[1]) <= 65535:
        sys.exit(__doc__)
    name, port, passphrase = args[0], int(args[1]), args[2]
    if not NAME_RE.match(name):
        sys.exit("The name may have 1 to 20 letters, digits, _ or -.")

    try:
        chat = Chat(name, port, passphrase, broadcast, iface)
    except OSError as e:
        sys.exit("Cannot open the sockets: %s" % e)
    mode = "broadcast 255.255.255.255" if broadcast else "multicast %s" % GROUP
    print("LAN chat on port %d (%s). Log: chat_%s.log. Commands: /msg /users /help /quit" % (port, mode, name))
    try:
        if not chat.join():
            sys.exit(1)
    except OSError as e:
        sys.exit("Cannot reach the network: %s (try --iface <your IP> or --broadcast)" % e)

    with out_lock:
        sys.stdout.write("> ")
        sys.stdout.flush()
    try:
        for line in sys.stdin:
            line = line.rstrip("\r\n")
            if line.strip() and not chat.command(line):
                break
            if not line.strip():
                with out_lock:
                    sys.stdout.write("> ")
                    sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    chat.leave()
    chat.close()
    print("\nBye.")


if __name__ == "__main__":
    main()
