#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

ssize_t read(int fd, void *buffer, size_t size)
{
    static ssize_t (*real_read)(int, void *, size_t);
    static int fired;
    if (!real_read)
        real_read = dlsym(RTLD_NEXT, "read");
    ssize_t result = real_read(fd, buffer, size);
    const char *source = getenv("ANTON_PROBE_SOURCE");
    const char *collision = getenv("ANTON_PROBE_DEST");
    struct stat opened;
    struct stat selected;
    if (result > 0 && !fired && source && fstat(fd, &opened) == 0 && stat(source, &selected) == 0
        && opened.st_dev == selected.st_dev && opened.st_ino == selected.st_ino) {
        fired = 1;
        if (collision) {
            if (mkdir(collision, 0700) != 0)
                _exit(71);
            int dir = open(collision, O_RDONLY | O_DIRECTORY);
            int keeper = openat(dir, "sentinel", O_WRONLY | O_CREAT | O_EXCL, 0600);
            if (keeper < 0 || write(keeper, "keep\n", 5) != 5)
                _exit(72);
            close(keeper);
            close(dir);
        } else {
            int mutable = open(source, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
            if (mutable < 0 || fchmod(mutable, (opened.st_mode & 0777) ^ 0100) != 0)
                _exit(73);
            close(mutable);
        }
    }
    return result;
}
