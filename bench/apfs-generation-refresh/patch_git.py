"""Install the private comparison probe into a disposable Git 2.55 source tree."""

import sys
from pathlib import Path

p = Path(sys.argv[1]) / "read-cache.c"
s = p.read_text()
prefix = "static int ce_compare_data(struct index_state *istate,"
marker = "\t\tif (!index_fd(istate, &oid, fd, st, OBJ_BLOB, ce->name, 0))"
assert s.count(prefix) == 1 and s.count(marker) == 1
s = s.replace(
    prefix,
    """#include <dlfcn.h>
#include "convert.h"
/* Experiment only: invoke an already-built verifier on a regular file Git opened. */
static int generation_match(struct index_state *istate, int fd, const char *path, const struct object_id *oid)
{
    static int initialized;
    static int (*verify)(int, const char *, const unsigned char *, int);
    if (!initialized) {
        const char *library = getenv("ANTON_PROBE_LIBRARY");
        initialized = 1;
        if (library && *library) {
            void *handle = dlopen(library, RTLD_NOW | RTLD_LOCAL);
            if (!handle)
                die("generation probe library unavailable");
            *(void **)(&verify) = dlsym(handle, "anton_probe_verify");
            if (!verify)
                die("generation probe entry point unavailable");
        }
    }
    if (verify) {
        struct conv_attrs ca;
        convert_attrs(istate, &ca, path);
        if (!ca.drv && !ca.ident && !ca.working_tree_encoding)
            return verify(fd, path, oid->hash, ca.crlf_action != CRLF_BINARY);
    }
    return 0;
}

"""
    + prefix,
)
s = s.replace(
    marker,
    """\t\tif (istate->repo->hash_algo->rawsz == 20 &&
                    generation_match(istate, fd, ce->name, &ce->oid)) {
                        close(fd);
                        return 0;
                }
"""
    + marker,
)
p.write_text(s)
