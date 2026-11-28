#include <fcntl.h>
#include <linux/fs.h>
#include <sys/ioctl.h>
#include <sys/stat.h>

static inline int benchmarkFiclone(int output, int input) {
    return ioctl(output, FICLONE, input);
}

static inline long benchmarkUtimeOmit(void) {
    return UTIME_OMIT;
}
