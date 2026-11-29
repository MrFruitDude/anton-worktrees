#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <inttypes.h>
#include <linux/fs.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

static int64_t ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) abort();
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void fd_path(int fd, char *path, size_t size) {
    char link[80];
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    ssize_t count = readlink(link, path, size - 1);
    if (count < 0) abort();
    path[count] = '\0';
}

static void align_first_artifact(int fd) {
    static int aligned;
    const char *gate = getenv("CARGO_BROWSER_GATE");
    if (gate == NULL || aligned) return;
    char source[4096];
    fd_path(fd, source, sizeof source);
    if (strstr(source, "/target/debug/deps/") == NULL) return;
    aligned = 1;
    char ready[4096];
    if (snprintf(ready, sizeof ready, "%s.ready", gate) >= (int)sizeof ready) abort();
    int signal = open(ready, O_WRONLY | O_CREAT | O_CLOEXEC, 0600);
    if (signal < 0) abort();
    close(signal);
    int64_t deadline = ns() + 120000000000;
    struct timespec delay = {.tv_nsec = 1000000};
    while (access(gate, F_OK) != 0) {
        if (ns() > deadline) abort();
        nanosleep(&delay, NULL);
    }
}

int ioctl(int fd, unsigned long request, ...) {
    va_list args;
    va_start(args, request);
    void *arg = va_arg(args, void *);
    va_end(args);
    if (request != FIDEDUPERANGE) {
        int (*real_ioctl)(int, unsigned long, ...) = dlsym(RTLD_NEXT, "ioctl");
        return real_ioctl(fd, request, arg);
    }

    align_first_artifact(fd);
    const int64_t start = ns();
    const int result = syscall(SYS_ioctl, fd, request, arg);
    const int64_t end = ns();
    const int saved_errno = errno;
    struct file_dedupe_range *range = arg;
    FILE *trace = fopen(getenv("CARGO_BROWSER_TRACE"), "a");
    if (trace == NULL) abort();
    char source[4096];
    fd_path(fd, source, sizeof source);
    for (unsigned i = 0; i < range->dest_count; ++i) {
        const struct file_dedupe_range_info *info = &range->info[i];
        char dest[4096];
        fd_path(info->dest_fd, dest, sizeof dest);
        fprintf(trace, "%lld\t%lld\t%d\t%d\t%llu\t%llu\t%llu\t%llu\t%d\t%ld\t%s\t%s\n",
                (long long)start, (long long)end, result, info->status, info->bytes_deduped,
                range->src_offset, info->dest_offset, range->src_length, getpriority(PRIO_PROCESS, 0),
                syscall(SYS_ioprio_get, 1, 0), source, dest);
    }
    fclose(trace);
    errno = saved_errno;
    return result;
}
