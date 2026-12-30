#ifdef WS_SIMULATION
/* The virtual six-axis backend does not access GPIO. */
#include "simulation.c"
#else
/* Orange Pi 4 Pro step/dir test firmware. GPIO is accessed via installed wiringOP.
 * wPi 5 = physical pin 11 (PL9), wPi 6 = physical pin 12 (PL8).
 * Motion is disarmed on startup and after any fault. No enable or homing pin.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define STEP "5"
#define DIR "6"
#define MAX_POSITION 200
#define GPIO "/usr/bin/gpio"

static volatile sig_atomic_t running = 1;
static int sock = -1, armed = 0, configured = 0, position = 0, target = 0;
static int direction = -1, valid = 0;
static char socket_path[108], event_path[108];
static double last_frame = 0, last_ping = 0;

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
static void pause_ms(long ms) {
    struct timespec t = {ms / 1000, (ms % 1000) * 1000000L};
    while (nanosleep(&t, &t) < 0 && errno == EINTR && running) {}
}
static void on_signal(int sig) { (void)sig; running = 0; }

static void report(const char *kind, const char *extra) {
    char buf[512];
    struct sockaddr_un addr = {0};
    addr.sun_family = AF_UNIX;
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", event_path);
    int n = snprintf(buf, sizeof(buf),
        "{\"source\":\"firmware\",\"kind\":\"%s\",\"armed\":%d,"
        "\"position\":%d,\"target\":%d%s}", kind, armed, position, target, extra);
    if (n > 0 && (size_t)n < sizeof(buf))
        sendto(sock, buf, (size_t)n, MSG_DONTWAIT, (struct sockaddr *)&addr, sizeof(addr));
}

/* Use only fixed arguments, and wait for each GPIO operation to complete. */
static int gpio_cmd(const char *op, const char *pin, const char *value) {
    pid_t p = fork();
    if (p < 0) return -1;
    if (p == 0) {
        int nullfd = open("/dev/null", O_WRONLY);
        if (nullfd >= 0) { dup2(nullfd, STDOUT_FILENO); close(nullfd); }
        execl(GPIO, GPIO, op, pin, value, (char *)NULL);
        _exit(127);
    }
    int status;
    while (waitpid(p, &status, 0) < 0) {
        if (errno != EINTR) return -1;
    }
    return WIFEXITED(status) && WEXITSTATUS(status) == 0 ? 0 : -1;
}
static int gpio_read(const char *pin) {
    int fd[2], status;
    char buf[32] = {0};
    if (pipe(fd) < 0) return -1;
    pid_t p = fork();
    if (p < 0) { close(fd[0]); close(fd[1]); return -1; }
    if (p == 0) {
        close(fd[0]);
        dup2(fd[1], STDOUT_FILENO);
        close(fd[1]);
        execl(GPIO, GPIO, "read", pin, (char *)NULL);
        _exit(127);
    }
    close(fd[1]);
    ssize_t n = read(fd[0], buf, sizeof(buf)-1);
    close(fd[0]);
    while (waitpid(p, &status, 0) < 0 && errno == EINTR) {}
    if (n < 1 || !WIFEXITED(status) || WEXITSTATUS(status)) return -1;
    if (buf[0] == '0') return 0;
    if (buf[0] == '1') return 1;
    return -1;
}
static void release_pins(void) {
    if (!configured) return;
    gpio_cmd("write", STEP, "0");
    gpio_cmd("mode", STEP, "in");
    gpio_cmd("write", DIR, "0");
    gpio_cmd("mode", DIR, "in");
    configured = 0;
    direction = -1;
}
static void hold_low(void) {
    if (!configured) return;
    gpio_cmd("write", STEP, "0");
    gpio_cmd("write", DIR, "0");
    direction = 0;
}
static void disarm(void) {
    armed = 0;
    hold_low();
}
static int configure_motor(void) {
    if (configured) return 0;
    configured = 1;
    if (gpio_cmd("mode", STEP, "out") || gpio_cmd("write", STEP, "0")
        || gpio_cmd("mode", DIR, "out") || gpio_cmd("write", DIR, "0")) {
        release_pins();
        return -1;
    }
    direction = 0;
    return 0;
}
static void test_io(void) {
    if (armed) { report("error", ",\"message\":\"Disarm before IO test\""); return; }
    int ok = 1;
    configured = 1;
    if (gpio_cmd("mode", STEP, "out") || gpio_cmd("write", STEP, "0")
        || gpio_cmd("mode", DIR, "out") || gpio_cmd("write", DIR, "0")) ok = 0;
    const char *pins[] = {STEP, DIR};
    for (int p = 0; p < 2 && ok && running; p++) {
        for (int i = 0; i < 2 && ok && running; i++) {
            if (gpio_cmd("write", pins[p], "1")) { ok = 0; break; }
            pause_ms(250);
            if (gpio_read(pins[p]) != 1) ok = 0;
            if (gpio_cmd("write", pins[p], "0")) ok = 0;
            pause_ms(250);
            if (gpio_read(pins[p]) != 0) ok = 0;
        }
    }
    if (ok && running) {
        hold_low();
        report("test_ok", ",\"message\":\"Pins 11 and 12 readback passed; held low\"");
    } else {
        release_pins();
        report("error", ",\"message\":\"GPIO test failed; inspect gpio permissions and pin mux\"");
    }
}
static void handle(const char *msg) {
    if (!strcmp(msg, "PING")) { last_ping = now(); return; }
    if (!strcmp(msg, "STOP")) { valid = 0; target = position; disarm(); report("disarmed", ""); return; }
    if (!strcmp(msg, "TEST")) { test_io(); return; }
    if (!strcmp(msg, "ARM")) {
        if (armed) return;
        if (!valid || now() - last_frame > 30 || now() - last_ping > 5) {
            report("error", ",\"message\":\"Fresh result and supervisor required to arm\"");
            return;
        }
        if (configure_motor()) {
            report("error", ",\"message\":\"GPIO setup failed\"");
            return;
        }
        /* The operator must place the mechanism at zero before arming. */
        position = 0;
        armed = 1;
        report("armed", "");
        return;
    }
    unsigned long seq;
    int cx, cy, area, used = 0;
    if (sscanf(msg, "F %lu %d %d %d %n", &seq, &cx, &cy, &area, &used) == 4
        && used && msg[used] == '\0' && cx >= 0 && cx <= 10000
        && cy >= 0 && cy <= 10000 && area >= 0 && area <= 10000) {
        (void)seq;
        last_frame = now();
        valid = area > 0;
        if (!valid && armed) { disarm(); report("disarmed", ""); }
        if (valid) target = (cx * MAX_POSITION + 5000) / 10000;
        char extra[128];
        snprintf(extra, sizeof(extra), ",\"seq\":%lu,\"cx\":%d,\"cy\":%d,\"area\":%d", seq, cx, cy, area);
        report("frame", extra);
    }
}
static void step_once(void) {
    int next = target > position ? 1 : 0;
    if (next != direction) {
        if (gpio_cmd("write", DIR, next ? "1" : "0")) goto fault;
        direction = next;
        report("direction", next ? ",\"value\":1" : ",\"value\":0");
        pause_ms(2);
    }
    report("step_start", "");
    if (gpio_cmd("write", STEP, "1")) goto fault;
    pause_ms(2);
    if (gpio_cmd("write", STEP, "0")) goto fault;
    position += next ? 1 : -1;
    report("step_done", "");
    return;
fault:
    disarm();
    report("error", ",\"message\":\"GPIO write failed; motion stopped\"");
}
int main(void) {
    if (prctl(PR_SET_PDEATHSIG, SIGTERM) || getppid() == 1) return 1;
    char cwd[256];
    if (!getcwd(cwd, sizeof(cwd))
        || snprintf(socket_path, sizeof(socket_path), "%s/.run/fw.sock", cwd) >= (int)sizeof(socket_path)
        || snprintf(event_path, sizeof(event_path), "%s/.run/events.sock", cwd) >= (int)sizeof(event_path)) {
        fprintf(stderr, "Workspace path too long\n"); return 1;
    }
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    sock = socket(AF_UNIX, SOCK_DGRAM, 0);
    if (sock < 0) { perror("socket"); return 1; }
    struct sockaddr_un addr = {0};
    addr.sun_family = AF_UNIX;
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", socket_path);
    if (bind(sock, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        perror("bind firmware socket"); close(sock); return 1;
    }
    if (configure_motor()) {
        report("error", ",\"message\":\"Cannot initialize GPIO low\"");
        close(sock); unlink(socket_path); return 1;
    }
    report("ready", "");
    double last_report = 0, next_step = 0;
    while (running) {
        struct pollfd pfd = {sock, POLLIN, 0};
        int r = poll(&pfd, 1, 20);
        if (r > 0 && (pfd.revents & POLLIN)) {
            char buf[128];
            ssize_t n = recv(sock, buf, sizeof(buf)-1, 0);
            if (n > 0) { buf[n] = '\0'; handle(buf); }
        } else if (r < 0 && errno != EINTR) break;
        double t = now();
        if (armed && (t-last_ping > 5 || t-last_frame > 30)) {
            disarm();
            report("error", ",\"message\":\"Watchdog disarmed motion\"");
        }
        if (armed && valid && position != target && t >= next_step && running) {
            step_once();
            next_step = now() + 0.1;
        }
        if (t-last_report >= 1) { report("status", ""); last_report = t; }
    }
    disarm();
    release_pins();
    close(sock);
    unlink(socket_path);
    return 0;
}
#endif /* WS_SIMULATION */
