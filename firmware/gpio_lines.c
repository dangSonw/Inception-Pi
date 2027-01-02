/* Linux GPIO character device v2. Lines are reserved exclusively. No global
 * GPIO export or pin mux writes. A signed pin map is translated by the CLI. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/gpio.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

static int request(int chip, int offset, int output, int active_low, int watch) {
    static const char *labels[] = {"2000000.pinctrl", "7025000.pinctrl"};
    if (chip < 0 || chip > 1 || offset < 0) {
        errno = EINVAL;
        return -1;
    }
    char path[48];
    snprintf(path, sizeof(path), "/dev/gpiochip%d", chip);
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    struct gpiochip_info info = {0};
    if (ioctl(fd, GPIO_GET_CHIPINFO_IOCTL, &info) < 0) {
        int error = errno;
        close(fd);
        errno = error;
        return -1;
    }
    if (strcmp(info.label, labels[chip]) || (unsigned)offset >= info.lines) {
        close(fd);
        errno = ENODEV;
        return -1;
    }
    struct gpio_v2_line_request req = {0};
    req.num_lines = 1;
    req.offsets[0] = offset;
    strcpy(req.consumer, "inception-axis");
    req.config.flags = output ? GPIO_V2_LINE_FLAG_OUTPUT :
        (GPIO_V2_LINE_FLAG_INPUT | GPIO_V2_LINE_FLAG_BIAS_PULL_UP);
    if (active_low) req.config.flags |= GPIO_V2_LINE_FLAG_ACTIVE_LOW;
    if (watch) req.config.flags |= GPIO_V2_LINE_FLAG_EDGE_RISING;
    if (output) {
        req.config.num_attrs = 1;
        req.config.attrs[0].attr.id = GPIO_V2_LINE_ATTR_ID_OUTPUT_VALUES;
        req.config.attrs[0].mask = 1;
        req.config.attrs[0].attr.values = 0;
    }
    int ok = ioctl(fd, GPIO_V2_GET_LINE_IOCTL, &req);
    int error = errno;
    close(fd);
    if (ok < 0) {
        errno = error;
        return -1;
    }
    if (watch && fcntl(req.fd, F_SETFL, O_NONBLOCK) < 0) {
        error = errno;
        close(req.fd);
        errno = error;
        return -1;
    }
    return req.fd;
}

int claim(int chip, int offset, int output, int active_low) {
    return request(chip, offset, output, active_low, 0);
}

int watch_input(int chip, int offset, int active_low) {
    return request(chip, offset, 0, active_low, 1);
}

int level(int fd) {
    struct gpio_v2_line_values data = {.mask=1};
    if (ioctl(fd, GPIO_V2_LINE_GET_VALUES_IOCTL, &data) < 0) return -1;
    return data.bits & 1;
}

int output_level(int fd, int active) {
    struct gpio_v2_line_values data = {.mask=1, .bits=active != 0};
    return ioctl(fd, GPIO_V2_LINE_SET_VALUES_IOCTL, &data);
}

/* A released or repeated active edge between samples is not a clear input. */
int contact(int fd) {
    struct gpio_v2_line_event events[2];
    ssize_t n = read(fd, events, sizeof(events));
    if (n < 0 && errno == EAGAIN) return level(fd);
    if (n < 0) return -1;
    if (n != (ssize_t)sizeof(events[0]) || events[0].id != GPIO_V2_LINE_EVENT_RISING_EDGE)
        return 2;
    int active = level(fd);
    return active == 0 ? 2 : active;
}

/* Positive result: 1-based input, then cancellation, then deadline.
 * A negative result is an I/O fault. Never queue or retry a rising edge. */
int guarded_output(int out, const int *inputs, int count, unsigned allowed,
                   int cancel, int64_t deadline_ns, int pulse, int *raised) {
    struct pollfd check[33];
    *raised = 0;
    if (count < 1 || count > 32) {
        errno = EINVAL;
        return -1;
    }
    for (int i = 0; i < count; i++) {
        check[i] = (struct pollfd){.fd=inputs[i], .events=POLLIN};
        int value = level(inputs[i]);
        if (value < 0) return -1;
        if (value && !(allowed & (1u << i))) return i+1;
    }
    check[count] = (struct pollfd){.fd=cancel, .events=POLLIN};
    int ready = poll(check, count+1, 0);
    if (ready < 0) return -1;
    if (ready) {
        for (int i = count; i >= 0; i--)
            if (check[i].revents) return i+1;
    }
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) < 0) return -1;
    if ((int64_t)now.tv_sec * 1000000000 + now.tv_nsec >= deadline_ns) return count+2;

    int result = output_level(out, 1);
    int error = errno;
    if (result == 0) {
        *raised = 1;
        if (!pulse) return 0;
        struct timespec high = {.tv_nsec=20000};
        while (nanosleep(&high, &high) < 0) {
            if (errno == EINTR) continue;
            result = -1;
            error = errno;
            break;
        }
    }
    if (output_level(out, 0) < 0) {
        error = errno;
        output_level(out, 0);
        result = -1;
    }
    errno = error;
    return result;
}
