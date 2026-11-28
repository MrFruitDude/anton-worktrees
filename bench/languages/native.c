#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef __APPLE__
#include <sys/clonefile.h>
#include <libproc.h>
#else
#include <linux/fs.h>
#include <sys/ioctl.h>
#endif

int transfer(int clone, const char *source, const char *destination) {
    int input = open(source, O_RDONLY);
    if (input < 0) return -1;
    struct stat info;
    int output = -1, result = -1;
    if (fstat(input, &info)) goto done;
#ifdef __APPLE__
    if (clone && clonefile(source, destination, 0)) goto done;
    output = open(destination, O_WRONLY | (clone ? 0 : O_CREAT | O_EXCL), 0600);
#else
    output = open(destination, O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (output >= 0 && clone && ioctl(output, FICLONE, input)) goto done;
#endif
    if (output < 0) goto done;
    if (!clone) {
        char buffer[65536];
        ssize_t count;
        while ((count = read(input, buffer, sizeof buffer)) > 0) {
            for (ssize_t offset = 0; offset < count;) {
                ssize_t written = write(output, buffer + offset, count - offset);
                if (written <= 0) goto done;
                offset += written;
            }
        }
        if (count < 0) goto done;
    }
#ifdef __APPLE__
    struct timespec times[] = {{0, UTIME_OMIT}, info.st_mtimespec};
#else
    struct timespec times[] = {{0, UTIME_OMIT}, info.st_mtim};
#endif
    if (fchmod(output, info.st_mode & 0777) || futimens(output, times) || fsync(output)) goto done;
    result = 0;
done:
    if (result) perror("transfer");
    if (output >= 0 && close(output)) result = -1;
    close(input);
    return result;
}

void report_io(void) {
#ifdef __APPLE__
    struct rusage_info_v2 usage;
    if (proc_pid_rusage(getpid(), RUSAGE_INFO_V2, (rusage_info_t *)&usage) == 0)
        printf("read_bytes: %llu\nwrite_bytes: %llu\n",
               usage.ri_diskio_bytesread, usage.ri_diskio_byteswritten);
#else
    FILE *io = fopen("/proc/self/io", "r");
    if (io) {
        char line[128];
        while (fgets(line, sizeof line, io)) fputs(line, stdout);
        fclose(io);
    }
#endif
}
