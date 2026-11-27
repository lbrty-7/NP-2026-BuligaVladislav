// Laboratory Work 2: A Coffee Shop Server
//
// One program, three roles, chosen on the command line:
//
//   coffee server   <port> [--workers N] [--stock stock.txt]
//   coffee client   <host> <port>
//   coffee provider <host> <port>
//
// Only the plain socket API is used: socket, bind, listen, accept, connect,
// send, recv, shutdown, close (Winsock on Windows, BSD sockets elsewhere).
//
// Protocol: text lines ending with '\n' (a '\r' before it is ignored),
// at most 256 bytes per line.
//
//   client -> server                     server -> client
//   MENU                                 MENU coffee=23 tea=40 croissant=12
//   ORDER coffee 2 croissant 1           ACCEPTED order=7 time=10s
//                                        REFUSED croissant left=0
//                                        ... later: READY order=7
//   ROLE provider | ROLE client          OK role=provider
//   DELIVER coffee 20 croissant 10       DELIVERED coffee=43 tea=40 croissant=22
//   HELP                                 HELP ...
//   QUIT                                 BYE
//   (anything wrong)                     ERROR <reason>
//                                        ALERT croissant=4   (provider only, unsolicited)

#if defined(_WIN32)
  #ifndef _WIN32_WINNT
    #define _WIN32_WINNT 0x0601
  #endif
  #ifndef NOMINMAX
    #define NOMINMAX
  #endif
  #include <winsock2.h>
  #include <ws2tcpip.h>
  #include <mstcpip.h>
#else
  #include <sys/socket.h>
  #include <sys/time.h>
  #include <netinet/in.h>
  #include <netinet/tcp.h>
  #include <arpa/inet.h>
  #include <netdb.h>
  #include <unistd.h>
  #include <signal.h>
  #include <cerrno>
#endif

#include <algorithm>
#include <array>
#include <atomic>
#include <cctype>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <deque>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <mutex>
#include <random>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

// ---------------------------------------------------------------------------
// Thin portability layer over the two socket APIs (no wrappers, just names)
// ---------------------------------------------------------------------------

#if defined(_WIN32)
using sock_t = SOCKET;
static const sock_t BAD_SOCK = INVALID_SOCKET;
static const int SHUT_BOTH = SD_BOTH;
static const int SHUT_SEND = SD_SEND;
static const int SEND_FLAGS = 0;
static int last_error() { return WSAGetLastError(); }
static void close_socket(sock_t s) { closesocket(s); }
static bool is_reset(int e) { return e == WSAECONNRESET || e == WSAECONNABORTED; }
static bool is_timeout(int e) { return e == WSAETIMEDOUT; }
static void net_init() {
    WSADATA d;
    if (WSAStartup(MAKEWORD(2, 2), &d) != 0) { std::cerr << "WSAStartup failed\n"; std::exit(1); }
}
#else
using sock_t = int;
static const sock_t BAD_SOCK = -1;
static const int SHUT_BOTH = SHUT_RDWR;
static const int SHUT_SEND = SHUT_WR;
  #if defined(MSG_NOSIGNAL)
static const int SEND_FLAGS = MSG_NOSIGNAL;   // no SIGPIPE when the peer is gone
  #else
static const int SEND_FLAGS = 0;
  #endif
static int last_error() { return errno; }
static void close_socket(sock_t s) { close(s); }
static bool is_reset(int e) { return e == ECONNRESET || e == ECONNABORTED || e == EPIPE; }
static bool is_timeout(int e) { return e == ETIMEDOUT; }
static void net_init() { signal(SIGPIPE, SIG_IGN); }
#endif

// Sends every byte of the buffer: one send() may send only a part of it.
static bool send_all(sock_t s, const char* data, size_t len) {
    while (len > 0) {
        int n = send(s, data, static_cast<int>(std::min<size_t>(len, 1 << 20)), SEND_FLAGS);
        if (n <= 0) return false;
        data += n;
        len -= static_cast<size_t>(n);
    }
    return true;
}

static std::string describe_recv_error(int e) {
    if (is_reset(e)) return "connection reset by peer (error " + std::to_string(e) + ")";
    if (is_timeout(e)) return "connection timed out, keep-alive got no answer (error " + std::to_string(e) + ")";
    return "receive failed (error " + std::to_string(e) + ")";
}

// ---------------------------------------------------------------------------
// Products
// ---------------------------------------------------------------------------

struct Product { const char* name; int seconds; };
static const Product PRODUCTS[] = {{"coffee", 4}, {"tea", 3}, {"croissant", 2}};
constexpr int NPROD = 3;
using Items = std::array<int, NPROD>;   // quantity of each product

static const size_t MAX_LINE = 256;     // longest accepted message, without '\n'
static const int MAX_QTY = 1000;        // larger quantities are rejected as wrong parameters
static const int LOW_STOCK = 5;         // "falls below 5" -> alert the provider

static int product_index(const std::string& name) {
    for (int i = 0; i < NPROD; ++i)
        if (name == PRODUCTS[i].name) return i;
    return -1;
}

static int prep_seconds(const Items& it) {
    int s = 0;
    for (int i = 0; i < NPROD; ++i) s += it[i] * PRODUCTS[i].seconds;
    return s;
}

static std::string items_str(const Items& it, bool skip_zero) {
    std::string r;
    for (int i = 0; i < NPROD; ++i) {
        if (skip_zero && it[i] == 0) continue;
        if (!r.empty()) r += ' ';
        r += std::string(PRODUCTS[i].name) + "=" + std::to_string(it[i]);
    }
    return r;
}

static std::string lower(std::string s) {
    for (auto& ch : s) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
    return s;
}
static std::string upper(std::string s) {
    for (auto& ch : s) ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
    return s;
}

// Parses "<product> <qty> <product> <qty> ..." (tokens after the command).
// The same product may appear twice; its quantities are added.
static bool parse_items(const std::vector<std::string>& tok, Items& out, std::string& err) {
    out.fill(0);
    if (tok.size() < 2) { err = "missing parameter: expected <product> <quantity> [<product> <quantity> ...]"; return false; }
    for (size_t i = 1; i < tok.size(); i += 2) {
        std::string name = lower(tok[i]);
        int p = product_index(name);
        if (p < 0) { err = "unknown product '" + tok[i] + "' (products: coffee, tea, croissant)"; return false; }
        if (i + 1 >= tok.size()) { err = "missing quantity for " + name; return false; }
        const std::string& q = tok[i + 1];
        bool digits = !q.empty() && q.size() <= 6 &&
                      std::all_of(q.begin(), q.end(), [](char c) { return c >= '0' && c <= '9'; });
        int v = digits ? std::stoi(q) : 0;
        if (!digits || v <= 0) { err = "quantity '" + q + "' for " + name + " is not a positive number"; return false; }
        if (v > MAX_QTY || out[p] + v > MAX_QTY) { err = "quantity for " + name + " is too large (max " + std::to_string(MAX_QTY) + ")"; return false; }
        out[p] += v;
    }
    return true;
}

// ---------------------------------------------------------------------------
// Server log: one line per event, with the endpoint of the client
// ---------------------------------------------------------------------------

static std::mutex g_log_mtx;

static void log_line(const std::string& who, const std::string& msg) {
    using namespace std::chrono;
    auto now = system_clock::now();
    auto ms = duration_cast<milliseconds>(now.time_since_epoch()).count() % 1000;
    std::time_t t = system_clock::to_time_t(now);
    std::tm tm{};
#if defined(_WIN32)
    localtime_s(&tm, &t);
#else
    localtime_r(&t, &tm);
#endif
    std::lock_guard<std::mutex> lk(g_log_mtx);
    std::cout << '[' << std::put_time(&tm, "%H:%M:%S") << '.' << std::setw(3) << std::setfill('0') << ms
              << std::setfill(' ') << "] " << std::left << std::setw(21) << who << ' ' << msg << std::endl;
}

// ---------------------------------------------------------------------------
// Connection and order
// ---------------------------------------------------------------------------

struct Connection {
    sock_t sock;
    std::string endpoint;            // "ip:port" of the client
    std::mutex send_mtx;             // the client thread and the workers both send on this socket
    std::atomic<bool> alive{true};
    std::atomic<bool> is_provider{false};

    Connection(sock_t s, std::string ep) : sock(s), endpoint(std::move(ep)) {}
    // The socket is closed only when nobody uses the object any more (the client
    // thread AND every order a worker may still hold). Closing it earlier would let
    // the OS reuse the same handle for a new client, and a late "READY" would go to
    // the wrong person.
    ~Connection() { close_socket(sock); }

    // One whole message per call, never interleaved with another thread's message.
    bool send_line(const std::string& line) {
        std::lock_guard<std::mutex> lk(send_mtx);
        if (!alive) return false;
        std::string data = line + "\n";
        if (!send_all(sock, data.data(), data.size())) {
            alive = false;
            shutdown(sock, SHUT_BOTH);   // wakes up the client thread blocked in recv()
            return false;
        }
        return true;
    }

    void kill() {
        alive = false;
        shutdown(sock, SHUT_BOTH);
    }
};

enum class OrderState { Queued, Preparing, Done, Cancelled };

struct Order {
    int id = 0;
    std::shared_ptr<Connection> conn;
    Items items{};
    int seconds = 0;
    // Both fields below are protected by Shop::q_mtx.
    OrderState state = OrderState::Queued;
    bool cancel = false;
};

// ---------------------------------------------------------------------------
// The shop: shared state of the server
// ---------------------------------------------------------------------------

class Shop {
public:
    Shop(int workers, std::string stock_file) : workers_(workers), stock_file_(std::move(stock_file)) {
        init_stock();
    }

    void start_workers() {
        for (int w = 1; w <= workers_; ++w)
            std::thread(&Shop::worker_loop, this, w).detach();
    }

    // Serves one connection from its own thread, from accept() to the end.
    void handle(std::shared_ptr<Connection> c) {
        log_line(c->endpoint, "CONNECT");
        c->send_line("WELCOME to the coffee shop. Commands: MENU, ORDER <product> <qty> ..., "
                     "ROLE provider, DELIVER <product> <qty> ..., HELP, QUIT");

        std::vector<std::shared_ptr<Order>> mine;   // orders of this connection (only this thread uses it)
        std::string buf;                            // bytes received but not yet cut into a message
        bool discarding = false;                    // inside a message that was too long
        bool quit = false;
        std::string reason;
        char tmp[512];

        while (!quit) {
            int n = recv(c->sock, tmp, sizeof(tmp), 0);
            if (n == 0) { reason = "connection closed by the client"; break; }
            if (n < 0) {
                reason = c->alive ? describe_recv_error(last_error()) : "connection dropped by the server (send failed)";
                break;
            }
            // Cut the byte stream into messages: a message ends at '\n'. A message that arrived
            // in two pieces stays in buf until its '\n' comes; two messages in one recv() are
            // both processed by this loop.
            for (int i = 0; i < n && !quit; ++i) {
                char ch = tmp[i];
                if (ch == '\n') {
                    if (discarding) { discarding = false; buf.clear(); continue; }
                    quit = process(c, buf, mine);
                    buf.clear();
                } else if (!discarding) {
                    buf.push_back(ch);
                    if (buf.size() > MAX_LINE) {
                        error(c, "message too long (max " + std::to_string(MAX_LINE) + " bytes); ignored up to the next newline");
                        buf.clear();
                        discarding = true;
                    }
                }
            }
            // forget orders that are finished, so the list does not grow forever
            if (mine.size() > 64) {
                std::lock_guard<std::mutex> lk(q_mtx);
                mine.erase(std::remove_if(mine.begin(), mine.end(), [](const std::shared_ptr<Order>& o) {
                    return o->state == OrderState::Done || o->state == OrderState::Cancelled;
                }), mine.end());
            }
        }
        if (quit) reason = "client said QUIT";

        c->kill();
        if (c->is_provider) {
            std::lock_guard<std::mutex> lk(prov_mtx);
            if (provider_ == c) provider_.reset();
            log_line(c->endpoint, "PROVIDER GONE, the shop goes on with the stock it has");
        }
        cancel_orders(c, mine);
        log_line(c->endpoint, "DISCONNECT: " + reason);
    }

private:
    int workers_;
    std::string stock_file_;

    std::mutex stock_mtx;                    // protects stock_
    Items stock_{};

    std::mutex q_mtx;                        // protects queue_ and the state/cancel of every order
    std::condition_variable q_cv;            // "an order was added"     (workers wait on it)
    std::condition_variable cancel_cv;       // "an order was cancelled" (preparing workers wait on it)
    std::deque<std::shared_ptr<Order>> queue_;

    std::mutex prov_mtx;                     // protects provider_
    std::shared_ptr<Connection> provider_;

    std::atomic<int> next_id_{1};

    // ---- stock -----------------------------------------------------------

    void init_stock() {
        if (!stock_file_.empty() && load_stock()) {
            log_line("server", "STOCK loaded from " + stock_file_ + ": " + items_str(stock_, false));
            return;
        }
        std::mt19937 rng(std::random_device{}());
        std::uniform_int_distribution<int> d(10, 50);
        for (int i = 0; i < NPROD; ++i) stock_[i] = d(rng);
        log_line("server", "STOCK random: " + items_str(stock_, false));
        save_stock();
    }

    bool load_stock() {
        std::ifstream f(stock_file_);
        if (!f) return false;
        Items s{};
        std::array<bool, NPROD> seen{};
        std::string name;
        int v;
        while (f >> name >> v) {
            int p = product_index(name);
            if (p < 0 || v < 0) return false;
            s[p] = v;
            seen[p] = true;
        }
        if (!std::all_of(seen.begin(), seen.end(), [](bool b) { return b; })) return false;
        stock_ = s;
        return true;
    }

    // Called with stock_mtx held, so the file always matches the stock.
    void save_stock() {
        if (stock_file_.empty()) return;
        std::ofstream f(stock_file_, std::ios::trunc);
        for (int i = 0; i < NPROD; ++i) f << PRODUCTS[i].name << ' ' << stock_[i] << '\n';
    }

    std::string menu() {
        std::lock_guard<std::mutex> lk(stock_mtx);
        return "MENU " + items_str(stock_, false) +
               " | time: coffee 4s, tea 3s, croissant 2s";
    }

    // Check-and-take in ONE critical section: two clients that want the last croissant
    // cannot both see "1 left".
    bool take(const Items& want, std::string& refusal, std::vector<int>& low) {
        std::lock_guard<std::mutex> lk(stock_mtx);
        for (int i = 0; i < NPROD; ++i)
            if (want[i] > stock_[i]) {
                if (!refusal.empty()) refusal += ' ';
                refusal += std::string(PRODUCTS[i].name) + " left=" + std::to_string(stock_[i]);
            }
        if (!refusal.empty()) return false;
        for (int i = 0; i < NPROD; ++i) {
            int before = stock_[i];
            stock_[i] -= want[i];
            if (before >= LOW_STOCK && stock_[i] < LOW_STOCK) low.push_back(i);
        }
        save_stock();
        return true;
    }

    void give_back(const Items& it) {
        std::lock_guard<std::mutex> lk(stock_mtx);
        for (int i = 0; i < NPROD; ++i) stock_[i] += it[i];
        save_stock();
    }

    Items add_delivery(const Items& it) {
        std::lock_guard<std::mutex> lk(stock_mtx);
        for (int i = 0; i < NPROD; ++i) stock_[i] += it[i];
        save_stock();
        return stock_;
    }

    // ---- provider alerts ---------------------------------------------------

    // Sent by the client thread whose order made the product fall below 5, right away.
    void alert(const std::vector<int>& low) {
        std::shared_ptr<Connection> p;
        { std::lock_guard<std::mutex> lk(prov_mtx); p = provider_; }
        int left[NPROD];
        { std::lock_guard<std::mutex> lk(stock_mtx); for (int i = 0; i < NPROD; ++i) left[i] = stock_[i]; }
        for (int i : low) {
            std::string msg = "ALERT " + std::string(PRODUCTS[i].name) + "=" + std::to_string(left[i]) + " (below " +
                              std::to_string(LOW_STOCK) + ")";
            if (p && p->send_line(msg)) log_line(p->endpoint, std::string("ALERT sent to the provider: ") + PRODUCTS[i].name + "=" + std::to_string(left[i]));
            else log_line("server", std::string("ALERT ") + PRODUCTS[i].name + "=" + std::to_string(left[i]) +
                                    ": no provider connected, it gets the alert when it connects");
        }
    }

    // Sent by the provider's own thread right after it says ROLE provider.
    void alert_on_connect(const std::shared_ptr<Connection>& p) {
        Items s;
        { std::lock_guard<std::mutex> lk(stock_mtx); s = stock_; }
        for (int i = 0; i < NPROD; ++i)
            if (s[i] < LOW_STOCK) {
                p->send_line("ALERT " + std::string(PRODUCTS[i].name) + "=" + std::to_string(s[i]) + " (below " +
                             std::to_string(LOW_STOCK) + ")");
                log_line(p->endpoint, std::string("ALERT sent to the provider on connect: ") + PRODUCTS[i].name + "=" + std::to_string(s[i]));
            }
    }

    // ---- orders ------------------------------------------------------------

    void worker_loop(int w) {
        const std::string me = "worker " + std::to_string(w);
        for (;;) {
            std::unique_lock<std::mutex> lk(q_mtx);
            q_cv.wait(lk, [&] { return !queue_.empty(); });
            std::shared_ptr<Order> o = queue_.front();          // the oldest waiting order
            queue_.pop_front();
            o->state = OrderState::Preparing;
            log_line(o->conn->endpoint, "PREPARING order=" + std::to_string(o->id) + " by " + me + " (" +
                                         std::to_string(o->seconds) + "s), still in queue: " + std::to_string(queue_.size()));

            // Preparation = waiting. The wait ends early if the client disappears.
            auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(o->seconds);
            bool cancelled = cancel_cv.wait_until(lk, deadline, [&] { return o->cancel; });
            if (cancelled) {
                o->state = OrderState::Cancelled;
                lk.unlock();
                give_back(o->items);
                log_line(o->conn->endpoint, "CANCELLED order=" + std::to_string(o->id) + " while " + me +
                                             " was preparing it; products back to stock: " + items_str(o->items, true));
                continue;
            }
            o->state = OrderState::Done;
            lk.unlock();

            if (o->conn->send_line("READY order=" + std::to_string(o->id)))
                log_line(o->conn->endpoint, "READY order=" + std::to_string(o->id) + " by " + me);
            else
                log_line(o->conn->endpoint, "READY order=" + std::to_string(o->id) + " by " + me + ", but the client is gone");
        }
    }

    void cancel_orders(const std::shared_ptr<Connection>& c, const std::vector<std::shared_ptr<Order>>& mine) {
        std::vector<std::shared_ptr<Order>> from_queue;
        bool preparing = false;
        {
            std::lock_guard<std::mutex> lk(q_mtx);
            for (auto& o : mine) {
                if (o->state == OrderState::Queued) {
                    queue_.erase(std::find(queue_.begin(), queue_.end(), o));
                    o->state = OrderState::Cancelled;
                    from_queue.push_back(o);
                } else if (o->state == OrderState::Preparing) {
                    o->cancel = true;           // the worker sees it and gives the products back
                    preparing = true;
                }
            }
        }
        if (preparing) cancel_cv.notify_all();
        for (auto& o : from_queue) {
            give_back(o->items);
            log_line(c->endpoint, "CANCELLED order=" + std::to_string(o->id) +
                                  " (was waiting in the queue); products back to stock: " + items_str(o->items, true));
        }
    }

    // ---- one message ---------------------------------------------------------

    void error(const std::shared_ptr<Connection>& c, const std::string& why) {
        c->send_line("ERROR " + why);
        log_line(c->endpoint, "ERROR " + why);
    }

    // Returns true when the connection must end (QUIT).
    bool process(const std::shared_ptr<Connection>& c, std::string line, std::vector<std::shared_ptr<Order>>& mine) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        for (unsigned char ch : line)
            if ((ch < 0x20 && ch != '\t') || ch > 0x7E) {
                error(c, "invalid bytes in message (only printable ASCII text is accepted)");
                return false;
            }
        std::istringstream in(line);
        std::vector<std::string> tok;
        for (std::string t; in >> t;) tok.push_back(t);
        if (tok.empty()) { error(c, "empty message; type HELP"); return false; }
        std::string cmd = upper(tok[0]);

        if (cmd == "MENU") {
            if (tok.size() != 1) { error(c, "MENU takes no parameters"); return false; }
            c->send_line(menu());
            log_line(c->endpoint, "MENU");
        } else if (cmd == "ORDER") {
            if (c->is_provider) { error(c, "the provider delivers, it does not order"); return false; }
            Items want;
            std::string err;
            if (!parse_items(tok, want, err)) { error(c, err); return false; }
            std::string refusal;
            std::vector<int> low;
            if (!take(want, refusal, low)) {
                c->send_line("REFUSED " + refusal);
                log_line(c->endpoint, "ORDER REFUSED " + items_str(want, true) + ": " + refusal);
                return false;
            }
            auto o = std::make_shared<Order>();
            o->id = next_id_++;
            o->conn = c;
            o->items = want;
            o->seconds = prep_seconds(want);
            // Answer at once (before the order can be prepared), then queue it.
            c->send_line("ACCEPTED order=" + std::to_string(o->id) + " time=" + std::to_string(o->seconds) + "s");
            {
                std::lock_guard<std::mutex> lk(q_mtx);   // logged under the lock: before any worker's PREPARING
                queue_.push_back(o);
                log_line(c->endpoint, "ORDER ACCEPTED order=" + std::to_string(o->id) + " " + items_str(want, true) + " time=" +
                                      std::to_string(o->seconds) + "s, in queue: " + std::to_string(queue_.size()));
            }
            q_cv.notify_one();
            mine.push_back(o);
            if (!low.empty()) alert(low);
        } else if (cmd == "DELIVER") {
            if (!c->is_provider) { error(c, "only the provider can deliver"); return false; }
            Items it;
            std::string err;
            if (!parse_items(tok, it, err)) { error(c, err); return false; }
            Items now = add_delivery(it);
            c->send_line("DELIVERED " + items_str(now, false));
            log_line(c->endpoint, "DELIVERY " + items_str(it, true) + " -> stock " + items_str(now, false));
        } else if (cmd == "ROLE") {
            if (tok.size() != 2) { error(c, "usage: ROLE provider | ROLE client"); return false; }
            std::string role = lower(tok[1]);
            if (role == "provider") {
                {
                    std::lock_guard<std::mutex> lk(prov_mtx);
                    if (provider_ && provider_ != c && provider_->alive) { error(c, "another provider is already connected"); return false; }
                    provider_ = c;
                    c->is_provider = true;
                }
                c->send_line("OK role=provider");
                log_line(c->endpoint, "ROLE provider");
                alert_on_connect(c);
            } else if (role == "client") {
                if (c->is_provider) {
                    std::lock_guard<std::mutex> lk(prov_mtx);
                    if (provider_ == c) provider_.reset();
                    c->is_provider = false;
                }
                c->send_line("OK role=client");
                log_line(c->endpoint, "ROLE client");
            } else {
                error(c, "unknown role '" + tok[1] + "' (provider or client)");
            }
        } else if (cmd == "HELP") {
            c->send_line("HELP MENU | ORDER <product> <qty> [<product> <qty> ...] | ROLE provider|client | "
                         "DELIVER <product> <qty> [...] (provider only) | QUIT. Products: coffee, tea, croissant");
        } else if (cmd == "QUIT") {
            c->send_line("BYE");
            return true;
        } else {
            error(c, "unknown command '" + tok[0] + "'; type HELP");
        }
        return false;
    }
};

// ---------------------------------------------------------------------------
// Server
// ---------------------------------------------------------------------------

static void set_socket_options(sock_t s) {
    // Keep-alive: notices a client whose network is gone even if neither side sends anything.
    int on = 1;
    setsockopt(s, SOL_SOCKET, SO_KEEPALIVE, reinterpret_cast<const char*>(&on), sizeof(on));
#if defined(_WIN32)
    tcp_keepalive ka{1, 10000, 2000};   // first probe after 10 s idle, then every 2 s (10 probes)
    DWORD ret = 0;
    WSAIoctl(s, SIO_KEEPALIVE_VALS, &ka, sizeof(ka), nullptr, 0, &ret, nullptr, nullptr);
    DWORD tmo = 5000;
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, reinterpret_cast<const char*>(&tmo), sizeof(tmo));
#else
  #if defined(TCP_KEEPIDLE)
    int idle = 10, intvl = 2, cnt = 5;
    setsockopt(s, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof(idle));
    setsockopt(s, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof(intvl));
    setsockopt(s, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof(cnt));
  #elif defined(TCP_KEEPALIVE)
    int idle = 10;
    setsockopt(s, IPPROTO_TCP, TCP_KEEPALIVE, &idle, sizeof(idle));
  #endif
    timeval tv{5, 0};
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
#endif
    // A client that never reads would fill its buffer and block our send() forever (while
    // holding its send mutex). After 5 s send() fails and the connection is dropped instead.
}

static int run_server(int port, int workers, const std::string& stock_file) {
    net_init();
    sock_t ls = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (ls == BAD_SOCK) { std::cerr << "socket() failed: " << last_error() << "\n"; return 1; }
#if !defined(_WIN32)
    int on = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &on, sizeof(on));
#endif
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);           // every interface: also other computers in the LAN
    addr.sin_port = htons(static_cast<unsigned short>(port));
    if (bind(ls, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
        std::cerr << "bind() to port " << port << " failed: " << last_error() << "\n";
        return 1;
    }
    if (listen(ls, SOMAXCONN) != 0) { std::cerr << "listen() failed: " << last_error() << "\n"; return 1; }

    Shop shop(workers, stock_file);
    shop.start_workers();
    log_line("server", "LISTEN on port " + std::to_string(port) + ", " + std::to_string(workers) + " workers (logical processors: " +
                       std::to_string(std::thread::hardware_concurrency()) + ")");

    for (;;) {
        sockaddr_in peer{};
        socklen_t len = sizeof(peer);
        sock_t s = accept(ls, reinterpret_cast<sockaddr*>(&peer), &len);
        if (s == BAD_SOCK) {
            log_line("server", "ERROR accept() failed: " + std::to_string(last_error()));
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
            continue;
        }
        char ip[INET_ADDRSTRLEN] = "?";
        inet_ntop(AF_INET, &peer.sin_addr, ip, sizeof(ip));
        std::string ep = std::string(ip) + ":" + std::to_string(ntohs(peer.sin_port));
        set_socket_options(s);
        auto c = std::make_shared<Connection>(s, ep);
        try {
            std::thread([&shop, c] {
                try { shop.handle(c); }
                catch (const std::exception& e) { log_line(c->endpoint, std::string("ERROR internal: ") + e.what()); c->kill(); }
            }).detach();
        } catch (const std::exception& e) {
            log_line(ep, std::string("ERROR cannot create a thread: ") + e.what());
        }
    }
}

// ---------------------------------------------------------------------------
// Client and provider (one interactive program, two roles)
// ---------------------------------------------------------------------------

static std::mutex g_out_mtx;
static std::atomic<bool> g_quitting{false};

static void show(const std::string& s, bool prompt = true) {
    std::lock_guard<std::mutex> lk(g_out_mtx);
    // '\r' brings the cursor back over the prompt, so the message is shown at once,
    // even while the user is in the middle of typing a line.
    std::cout << "\r<< " << s << "\n";
    if (prompt) std::cout << "> ";
    std::cout << std::flush;
}

static int run_client(const std::string& host, const std::string& port, bool provider) {
    net_init();
    addrinfo hints{}, *res = nullptr;
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_protocol = IPPROTO_TCP;
    if (getaddrinfo(host.c_str(), port.c_str(), &hints, &res) != 0) { std::cerr << "cannot resolve " << host << "\n"; return 1; }
    sock_t s = BAD_SOCK;
    for (addrinfo* a = res; a; a = a->ai_next) {
        s = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
        if (s == BAD_SOCK) continue;
        if (connect(s, a->ai_addr, static_cast<int>(a->ai_addrlen)) == 0) break;
        close_socket(s);
        s = BAD_SOCK;
    }
    freeaddrinfo(res);
    if (s == BAD_SOCK) { std::cerr << "cannot connect to " << host << ":" << port << "\n"; return 1; }
    std::cout << "connected to " << host << ":" << port << " as " << (provider ? "provider" : "client")
              << " (type HELP; QUIT to leave)" << std::endl;

    if (provider) {
        const char* hello = "ROLE provider\n";
        send_all(s, hello, std::strlen(hello));
    }

    // Receiving thread: shows every message as soon as it arrives.
    std::thread rx([s] {
        std::string buf;
        char tmp[1024];
        for (;;) {
            int n = recv(s, tmp, sizeof(tmp), 0);
            if (n <= 0) break;
            buf.append(tmp, static_cast<size_t>(n));
            size_t pos;
            while ((pos = buf.find('\n')) != std::string::npos) {
                std::string line = buf.substr(0, pos);
                if (!line.empty() && line.back() == '\r') line.pop_back();
                buf.erase(0, pos + 1);
                show(line);
            }
        }
        show(g_quitting ? "disconnected" : "the server closed the connection; exiting", false);
        close_socket(s);
        // The main thread may be blocked reading the keyboard; it cannot be woken up
        // portably, so the whole process ends here, cleanly flushed.
        std::cout.flush();
        std::fflush(stdout);
        std::_Exit(0);
    });

    { std::lock_guard<std::mutex> lk(g_out_mtx); std::cout << "> " << std::flush; }
    std::string line;
    while (std::getline(std::cin, line)) {
        if (line.empty()) { std::lock_guard<std::mutex> lk(g_out_mtx); std::cout << "> " << std::flush; continue; }
        std::string data = line + "\n";
        if (upper(line).rfind("QUIT", 0) == 0) g_quitting = true;
        if (!send_all(s, data.data(), data.size())) break;
        { std::lock_guard<std::mutex> lk(g_out_mtx); std::cout << "> " << std::flush; }
    }
    // keyboard closed (Ctrl+Z / Ctrl+D) or QUIT: tell the server we are done, wait for it to close
    g_quitting = true;
    shutdown(s, SHUT_SEND);
    rx.join();
    return 0;
}

// ---------------------------------------------------------------------------

static void usage() {
    std::cerr << "usage:\n"
                 "  coffee server   <port> [--workers N] [--stock stock.txt]\n"
                 "  coffee client   <host> <port>\n"
                 "  coffee provider <host> <port>\n";
}

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(true);
    if (argc < 3) { usage(); return 1; }
    std::string role = argv[1];
    if (role == "server") {
        int port = std::atoi(argv[2]);
        int workers = static_cast<int>(std::thread::hardware_concurrency());
        if (workers <= 0) workers = 4;
        std::string stock;
        for (int i = 3; i + 1 < argc; i += 2) {
            std::string k = argv[i];
            if (k == "--workers") workers = std::max(1, std::atoi(argv[i + 1]));
            else if (k == "--stock") stock = argv[i + 1];
            else { usage(); return 1; }
        }
        if (port <= 0 || port > 65535) { usage(); return 1; }
        return run_server(port, workers, stock);
    }
    if ((role == "client" || role == "provider") && argc >= 4) return run_client(argv[2], argv[3], role == "provider");
    usage();
    return 1;
}
