#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

static uint64_t pread_calls;
static uint64_t pread_bytes;
static uint64_t mincore_calls;

ssize_t pread64(int fd, void *buffer, size_t size, off64_t offset)
{
    static ssize_t (*read_at)(int, void *, size_t, off64_t);
    if (!read_at)
        read_at = dlsym(RTLD_NEXT, "pread64");
    ssize_t got = read_at(fd, buffer, size, offset);
    pread_calls++;
    if (got > 0)
        pread_bytes += (uint64_t)got;
    return got;
}

int mincore(void *memory, size_t length, unsigned char *flags)
{
    static int (*query)(void *, size_t, unsigned char *);
    mincore_calls++;
    if (getenv("ANTON_TEST_MINCORE_FAIL")) {
        errno = ENOMEM;
        return -1;
    }
    if (!query)
        query = dlsym(RTLD_NEXT, "mincore");
    return query(memory, length, flags);
}

__attribute__((destructor)) static void report(void)
{
    dprintf(STDERR_FILENO, "{\"process_pread_calls\":%llu,\"process_pread_bytes\":%llu,"
            "\"mincore_calls\":%llu}\n",
            (unsigned long long)pread_calls, (unsigned long long)pread_bytes,
            (unsigned long long)mincore_calls);
}
