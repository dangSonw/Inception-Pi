/* Linux GPIO character device v2. Lines are reserved exclusively. No global
 * GPIO export or pin mux writes. A signed pin map is translated by the CLI. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/gpio.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

int claim(int chip, int offset, int output, int active_low) {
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
    req.config.flags = output ? GPIO_V2_LINE_FLAG_OUTPUT : GPIO_V2_LINE_FLAG_INPUT;
    if (active_low) req.config.flags |= GPIO_V2_LINE_FLAG_ACTIVE_LOW;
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
    return req.fd;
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
