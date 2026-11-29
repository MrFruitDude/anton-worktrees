#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <linux/filter.h>
#include <linux/fs.h>
#include <linux/ptrace.h>
#include <linux/seccomp.h>
#include <signal.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <sys/user.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int64_t now(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) abort();
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void check(long result, const char *operation) {
    if (result < 0) {
        perror(operation);
        exit(125);
    }
}

static void trace(long request, pid_t pid, long data) {
    check(syscall(SYS_ptrace, request, pid, 0, data), "ptrace");
}

static void resume_seccomp(pid_t pid) {
    trace(PTRACE_CONT, pid, 0);
}

static void child_main(char **args) {
    struct sock_filter instructions[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_ioctl, 0, 2),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[1])),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, FIDEDUPERANGE, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_TRACE),
    };
    struct sock_fprog program = {
        .len = sizeof instructions / sizeof instructions[0], .filter = instructions
    };
    trace(PTRACE_TRACEME, 0, 0);
    raise(SIGSTOP);
    check(prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "no_new_privs");
    check(prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &program), "seccomp");
    execv(args[0], args);
    perror("exec");
    _exit(127);
}

static void read_child(pid_t pid, unsigned long address, void *out, size_t size) {
    struct iovec local = {.iov_base = out, .iov_len = size};
    struct iovec remote = {.iov_base = (void *)address, .iov_len = size};
    if (process_vm_readv(pid, &local, 1, &remote, 1, 0) != (ssize_t)size) abort();
}

static void fd_path(pid_t pid, int fd, char *path, size_t size) {
    char link[128];
    snprintf(link, sizeof link, "/proc/%d/fd/%d", pid, fd);
    ssize_t length = readlink(link, path, size - 1);
    if (length < 0) abort();
    path[length] = '\0';
}

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    FILE *output = fopen(argv[1], "w");
    if (!output) return 2;
    pid_t pid = fork();
    check(pid, "fork");
    if (pid == 0) child_main(&argv[2]);
    int status;
    check(waitpid(pid, &status, 0), "wait");
    if (!WIFSTOPPED(status)) return 125;
    trace(PTRACE_SETOPTIONS, pid,
          PTRACE_O_TRACESECCOMP | PTRACE_O_TRACESYSGOOD | PTRACE_O_EXITKILL);
    resume_seccomp(pid);
    for (;;) {
        check(waitpid(pid, &status, 0), "wait");
        if (WIFEXITED(status)) return WEXITSTATUS(status);
        if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
        if ((unsigned)status >> 16 != PTRACE_EVENT_SECCOMP) {
            int signal = WSTOPSIG(status);
            trace(PTRACE_CONT, pid, signal == SIGTRAP ? 0 : signal);
            continue;
        }
        struct user_regs_struct entry, exit_regs;
        trace(PTRACE_GETREGS, pid, (long)&entry);
        int64_t start = now();
        trace(PTRACE_SYSCALL, pid, 0);
        check(waitpid(pid, &status, 0), "syscall exit");
        int64_t end = now();
        if (!WIFSTOPPED(status) || WSTOPSIG(status) != (SIGTRAP | 0x80)) return 125;
        trace(PTRACE_GETREGS, pid, (long)&exit_regs);
        char source[4096];
        fd_path(pid, (int)entry.rdi, source, sizeof source);
        struct file_dedupe_range range;
        read_child(pid, entry.rdx, &range, sizeof range);
        for (unsigned j = 0; j < range.dest_count; ++j) {
            struct file_dedupe_range_info info;
            read_child(pid, entry.rdx + offsetof(struct file_dedupe_range, info) + j * sizeof info,
                       &info, sizeof info);
            char destination[4096];
            fd_path(pid, info.dest_fd, destination, sizeof destination);
            fprintf(output, "%" PRId64 "\t%" PRId64 "\t%lld\t%d\t%llu\t%llu\t%llu\t%s\t%s\n",
                    start, end, (long long)exit_regs.rax, info.status, info.bytes_deduped,
                    range.src_offset, range.src_length, source, destination);
        }
        fflush(output);
        resume_seccomp(pid);
    }
}
