/* Virtual outputs for WS_SIMULATION. Every STEP is acknowledged by the plant. */
#define _GNU_SOURCE
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t running = 1;
static int io;
enum output { IDLE, MOTOR, CUTTER, SERVO };

struct motion {
    enum output output;
    int axis, direction, remaining, total;
    int angle, target, interval_us;
    long long due, cut_until;
};

static void stop_signal(int sig) {
    (void)sig;
    running = 0;
}

static long long now_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000LL + t.tv_nsec / 1000;
}

static int address(struct sockaddr_un *addr, const char *path) {
    if (strlen(path) >= sizeof(addr->sun_path)) return -1;
    memset(addr, 0, sizeof(*addr));
    addr->sun_family = AF_UNIX;
    strcpy(addr->sun_path, path);
    return 0;
}

/* 1 = accepted, 0 = plant blocked this output, -1 = transport fault. */
static int exchange(const char *msg) {
    size_t length = strlen(msg);
    while (length) {
        ssize_t n = send(io, msg, length, MSG_NOSIGNAL);
        if (n <= 0) return -1;
        msg += n;
        length -= (size_t)n;
    }
    char reply[16];
    size_t used = 0;
    while (used < sizeof(reply) - 1) {
        ssize_t n = recv(io, reply + used, sizeof(reply) - 1 - used, 0);
        if (n <= 0) return -1;
        used += (size_t)n;
        if (reply[used - 1] == '\n') {
            reply[used] = 0;
            if (!strcmp(reply, "OK\n")) return 1;
            if (!strcmp(reply, "BLOCK\n")) return 0;
            return -1;
        }
    }
    return -1;
}

/* Ease into and out of a move without changing its pulse count. Keep the
 * timed cutter plunge on its own fixed feed and deadline. */
static int move_period(const struct motion *m) {
    int base = m->interval_us;
    if (m->cut_until || m->total < 8) return base;
    int ramp = 85000 / base;
    if (ramp > m->total / 2) ramp = m->total / 2;
    int edge = m->total - m->remaining;
    if (edge >= m->remaining) edge = m->remaining - 1;
    if (edge < 0 || edge >= ramp) return base;
    double t = (double)edge / ramp;
    double blend = t * t * (3 - 2*t);
    return (int)(base * (1 + 2.5*(1 - blend)));
}

static int command(struct motion *m, const char *cmd, int default_interval) {
    if (!strcmp(cmd, "STOP")) {
        m->output = IDLE;
        return exchange("STOP\n");
    }
    if (m->output != IDLE) return exchange("BUSY\n");
    int index, delta, interval = default_interval, ms, from, to;
    char extra, msg[96];
    m->cut_until = 0;
    if (sscanf(cmd, "PLUNGE %d %d %c", &delta, &ms, &extra) == 2 &&
        delta > 0 && delta <= 100000000 && ms >= 100 && ms <= 5000) {
        /* Spin up for 15%, feed Z during the next 65%, then stop the DC motor. */
        m->output = MOTOR;
        m->axis = 2;
        m->direction = 1;
        m->remaining = delta;
        m->interval_us = ms * 650 / delta;
        if (m->interval_us < 100) m->interval_us = 100;
        m->cut_until = now_us() + ms * 1000;
        m->due = m->cut_until - ms * 850;
        int accepted = exchange("DC 1\n");
        if (accepted <= 0) {
            m->output = IDLE;
            return accepted;
        }
        snprintf(msg, sizeof(msg), "START 2 1 %d\n", delta);
    } else if ((sscanf(cmd, "MOVE %d %d %d %c", &index, &delta, &interval, &extra) == 3 ||
         sscanf(cmd, "MOVE %d %d %c", &index, &delta, &extra) == 2) &&
        index >= 0 && index < 6 && delta && delta >= -100000000 && delta <= 100000000 &&
        interval >= 100 && interval <= 100000) {
        m->output = MOTOR;
        m->axis = index;
        m->direction = delta > 0 ? 1 : -1;
        m->total = m->remaining = abs(delta);
        m->interval_us = interval;
        m->due = now_us() + move_period(m);
        snprintf(msg, sizeof(msg), "START %d %d %d\n", index, m->direction, m->remaining);
    } else if (sscanf(cmd, "CUT %d %c", &ms, &extra) == 1 && ms >= 100 && ms <= 5000) {
        m->output = CUTTER;
        m->due = now_us() + ms * 1000;
        snprintf(msg, sizeof(msg), "DC 1\n");
    } else if (sscanf(cmd, "SERVO %d %d %c", &from, &to, &extra) == 2 &&
               from >= 0 && from <= 180 && to >= 0 && to <= 180) {
        m->output = SERVO;
        m->angle = from;
        m->target = to;
        m->due = now_us() + 20000;
        snprintf(msg, sizeof(msg), "ANGLE %d\n", from);
    } else {
        return exchange("INVALID\n");
    }
    int accepted = exchange(msg);
    if (!accepted) m->output = IDLE;
    return accepted;
}

static int tick(struct motion *m) {
    char msg[64];
    int last;
    if (m->output == MOTOR) {
        if (m->cut_until && now_us() >= m->cut_until) {
            m->output = IDLE;
            return exchange("CUT_TIMEOUT\n");
        }
        snprintf(msg, sizeof(msg), "STEP %d %d\n", m->axis, m->direction);
        last = --m->remaining == 0;
        m->due = now_us() + move_period(m);
    } else if (m->output == SERVO) {
        int delta = m->target - m->angle;
        if (delta > 3) delta = 3;
        if (delta < -3) delta = -3;
        m->angle += delta;
        snprintf(msg, sizeof(msg), "ANGLE %d\n", m->angle);
        last = m->angle == m->target;
        m->due = now_us() + 20000;
    } else {
        snprintf(msg, sizeof(msg), "DC 0\n");
        last = 1;
    }
    int accepted = exchange(msg);
    if (accepted > 0 && last && m->output == MOTOR && m->cut_until) {
        m->output = CUTTER;
        m->due = m->cut_until;
        return accepted;
    }
    if (!accepted || last) m->output = IDLE;
    if (accepted > 0 && last) return exchange("DONE\n");
    return accepted;
}

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    int interval = atoi(argv[3]);
    if (interval < 1 || interval > 100) return 2;
    signal(SIGTERM, stop_signal);
    signal(SIGINT, stop_signal);
    if (prctl(PR_SET_PDEATHSIG, SIGTERM) || getppid() == 1) return 1;

    io = socket(AF_UNIX, SOCK_STREAM, 0);
    int cmd = socket(AF_UNIX, SOCK_DGRAM, 0);
    struct sockaddr_un addr;
    if (io < 0 || cmd < 0 || address(&addr, argv[1]) ||
        connect(io, (void *)&addr, sizeof(addr))) {
        perror("sim IO");
        return 1;
    }
    struct timeval timeout = {1, 0};
    if (setsockopt(io, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) ||
        setsockopt(io, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout))) return 1;
    if (address(&addr, argv[2])) return 1;
    unlink(argv[2]);
    if (bind(cmd, (void *)&addr, sizeof(addr))) return 1;

    struct motion motion = {0};
    long long heartbeat = now_us() + 500000;
    int ok = exchange("READY\n");
    while (running && ok >= 0) {
        long long due = heartbeat;
        if (motion.output != IDLE && motion.due < due) due = motion.due;
        long long wait = due - now_us();
        if (wait < 0) wait = 0;
        struct timespec delay = {wait / 1000000, (wait % 1000000) * 1000};
        struct pollfd input = {cmd, POLLIN, 0};
        int n = ppoll(&input, 1, &delay, NULL);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 || (input.revents & (POLLERR | POLLHUP | POLLNVAL))) {
            ok = -1;
            break;
        }
        if (input.revents & POLLIN) {
            char msg[128];
            ssize_t count = recv(cmd, msg, sizeof(msg)-1, 0);
            if (count < 0) {
                ok = -1;
                break;
            }
            msg[count] = 0;
            ok = command(&motion, msg, interval * 1000);
        } else if (motion.output != IDLE && now_us() >= motion.due) {
            ok = tick(&motion);
        } else if (now_us() >= heartbeat) {
            ok = exchange("PING\n");
        }
        if (ok >= 0) heartbeat = now_us() + 500000;
    }
    close(cmd);
    close(io);
    unlink(argv[2]);
    return ok < 0 ? 1 : 0;
}
