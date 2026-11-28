// Test-only interposition on the opt-in process. After exec into stock Git,
// getprogname changes and all filesystem calls go directly to libSystem.
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/attr.h>
#include <unistd.h>

static int fail(const char *op) {
  static _Atomic unsigned matches;
  const char *expected = getenv("ANTON_FAULT_BINARY");
  const char *wanted = getenv("ANTON_FAULT_SYSCALL");
  if (!expected || !wanted || strcmp(expected, getprogname()) ||
      strcmp(wanted, op))
    return 0;
  if (atomic_fetch_add(&matches, 1) != 2)
    return 0;
  int fd = open(getenv("ANTON_FAULT_MARK"), O_CREAT | O_WRONLY | O_EXCL, 0600);
  if (fd >= 0) {
    (void)write(fd, op, strlen(op));
    close(fd);
  }
  errno = EIO;
  return 1;
}
static int bulk(int fd, struct attrlist *a, void *b, size_t s, uint64_t flags) {
  if (fail("getattrlistbulk"))
    return -1;
  return getattrlistbulk(fd, a, b, s, flags);
}
static int change(const char *p, void *a, void *b, size_t n, u_int32_t f) {
  if (fail("setattrlist"))
    return -1;
  return setattrlist(p, a, b, n, f);
}
#define HOOK(f, g)                                                             \
  __attribute__((used, section("__DATA,__interpose"))) static struct {         \
    const void *r, *o;                                                         \
  } h_##g = {f, g};
HOOK(bulk, getattrlistbulk)
HOOK(change, setattrlist)
