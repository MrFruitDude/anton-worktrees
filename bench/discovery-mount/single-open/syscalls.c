#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/ptrace.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

extern long ptrace(int request, ...);

static void fail(const char *message)
{
    perror(message);
    exit(1);
}

int main(int argc, char **argv)
{
    if (argc < 3)
        return 2;
    pid_t child = fork();
    if (child < 0)
        fail("fork");
    if (child == 0) {
        if (ptrace(PTRACE_TRACEME, 0, 0, 0) < 0)
            fail("PTRACE_TRACEME");
        raise(SIGSTOP);
        execv(argv[2], &argv[2]);
        fail("execv");
    }
    int status;
    if (waitpid(child, &status, 0) != child || !WIFSTOPPED(status))
        fail("initial wait");
    if (ptrace(PTRACE_SETOPTIONS, child, 0, PTRACE_O_TRACESYSGOOD | PTRACE_O_EXITKILL) < 0)
        fail("PTRACE_SETOPTIONS");

    unsigned long total = 0, opens = 0, open_beneath = 0, dup_fds = 0, closes = 0, stats = 0;
    unsigned long dir_entries = 0, mount_checks = 0, open_path = 0, open_directory = 0;
    int signal = 0;
    for (;;) {
        if (ptrace(PTRACE_SYSCALL, child, 0, signal) < 0 || waitpid(child, &status, 0) != child)
            fail("trace");
        if (WIFEXITED(status) || WIFSIGNALED(status))
            break;
        signal = WSTOPSIG(status);
        if (signal == SIGTRAP) {
            signal = 0;
            continue;
        }
        if (signal != (SIGTRAP | 0x80))
            continue;
        signal = 0;
        struct ptrace_syscall_info info;
        if (ptrace(PTRACE_GET_SYSCALL_INFO, child, sizeof info, &info) < 0)
            fail("PTRACE_GET_SYSCALL_INFO");
        if (info.op != PTRACE_SYSCALL_INFO_ENTRY)
            continue;
        total++;
        switch (info.entry.nr) {
        case SYS_openat:
            opens++;
            break;
        case SYS_openat2: {
            open_beneath++;
            errno = 0;
            long flags = ptrace(PTRACE_PEEKDATA, child, info.entry.args[2], 0);
            if (flags == -1 && errno)
                fail("read openat2 flags");
            open_path += !!(flags & O_PATH);
            open_directory += !!(flags & O_DIRECTORY);
            break;
        }
        case SYS_fcntl:
            dup_fds += info.entry.args[1] == F_DUPFD_CLOEXEC;
            break;
        case SYS_close:
            closes++;
            break;
        case SYS_fstat:
        case SYS_newfstatat:
        case SYS_statx:
            stats++;
            break;
        case SYS_getdents64:
            dir_entries++;
            break;
        case SYS_fstatfs:
            mount_checks++;
            break;
        }
    }

    FILE *output = fopen(argv[1], "a");
    if (output == NULL)
        fail("open trace file");
    fprintf(output,
            "{\"total\":%lu,\"openat\":%lu,\"openat2\":%lu,\"openat2_path\":%lu,"
            "\"openat2_directory\":%lu,\"fd_dups\":%lu,\"close\":%lu,"
            "\"metadata\":%lu,\"getdents64\":%lu,\"fstatfs\":%lu}\n",
            total, opens, open_beneath, open_path, open_directory, dup_fds, closes,
            stats, dir_entries, mount_checks);
    if (fclose(output) != 0)
        fail("write trace file");
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
