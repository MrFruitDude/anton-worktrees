#define _DEFAULT_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 2) {
        return 2;
    }
    pid_t child = fork();
    if (child < 0) {
        perror("fork");
        return 2;
    }
    if (child == 0) {
        execv(argv[1], argv + 1);
        perror("execv");
        _exit(127);
    }
    siginfo_t info;
    int waited;
    do {
        waited = waitid(P_PID, (id_t)child, &info, WEXITED | WNOWAIT);
    } while (waited < 0 && errno == EINTR);
    if (waited < 0) {
        perror("waitid");
        return 2;
    }
    char path[64];
    snprintf(path, sizeof(path), "/proc/%ld/io", (long)child);
    FILE *io = fopen(path, "r");
    if (!io) {
        perror("proc io");
        return 2;
    }
    uint64_t process_bytes = 0, read_calls = 0, device_bytes = 0;
    char key[32];
    uint64_t value;
    while (fscanf(io, "%31s %" SCNu64, key, &value) == 2) {
        if (strcmp(key, "rchar:") == 0) {
            process_bytes = value;
        } else if (strcmp(key, "syscr:") == 0) {
            read_calls = value;
        } else if (strcmp(key, "read_bytes:") == 0) {
            device_bytes = value;
        }
    }
    fclose(io);
    struct rusage usage;
    int status;
    do {
        waited = wait4(child, &status, 0, &usage);
    } while (waited < 0 && errno == EINTR);
    if (waited < 0) {
        perror("wait4");
        return 2;
    }
    fprintf(stderr,
            "{\"user_s\":%.6f,\"system_s\":%.6f,\"peak_rss_kib\":%ld,"
            "\"read_process_bytes\":%" PRIu64 ",\"read_calls\":%" PRIu64 ","
            "\"read_device_bytes\":%" PRIu64 "}\n",
            usage.ru_utime.tv_sec + usage.ru_utime.tv_usec * 1e-6,
            usage.ru_stime.tv_sec + usage.ru_stime.tv_usec * 1e-6,
            usage.ru_maxrss, process_bytes, read_calls, device_bytes);
    return WIFEXITED(status) ? WEXITSTATUS(status) : 2;
}
