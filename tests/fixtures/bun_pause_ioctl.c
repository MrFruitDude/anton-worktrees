/* Stop the fixture worker after Btrfs shares a range and before SQLite commits. */
#include <linux/fs.h>
#include <signal.h>
#include <stdarg.h>
#include <sys/syscall.h>
#include <unistd.h>

int ioctl(int fd, unsigned long request, ...)
{
    va_list args;
    va_start(args, request);
    void *arg = va_arg(args, void *);
    va_end(args);

    int rc = (int)syscall(SYS_ioctl, fd, request, arg);
    if (rc == 0 && request == FIDEDUPERANGE) {
        struct file_dedupe_range *range = arg;
        if (range->dest_count == 1 && range->info[0].bytes_deduped != 0)
            raise(SIGSTOP);
    }
    return rc;
}
