/* Forward directly to the next Git on PATH. Only candidate worktree adds
 * enter Python. /usr/bin/git remains directly available to every client. */
#define _GNU_SOURCE
#include <sys/stat.h>
#include <unistd.h>
#include <limits.h>
#include <sys/types.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

struct file_identity {
    dev_t device;
    ino_t inode;
};

int main(int argc, char **argv) {
    char self[PATH_MAX], real[PATH_MAX], candidate[PATH_MAX], python_script[PATH_MAX];
    struct stat me, other;
#ifdef __APPLE__
    uint32_t size = sizeof(candidate);
    if (_NSGetExecutablePath(candidate, &size) || !realpath(candidate, self)) return 126;
#else
    if (!realpath("/proc/self/exe", self)) return 126;
#endif
    if (stat(self, &me)) return 126;
    char *paths = strdup(getenv("PATH") ? getenv("PATH") : "/usr/bin:/bin");
    if (!paths) return 126;
    size_t entries = 1, used = 0;
    for (const char *ch = paths; *ch; ch++) entries += (*ch == ':');
    struct file_identity *seen = calloc(entries, sizeof(*seen));
    if (!seen) {
        free(paths);
        return 126;
    }
    char *list = paths, *dir;
    int found = 0, passed_self = 0;
    while ((dir = strsep(&list, ":")) != NULL) {
        if (snprintf(candidate,sizeof(candidate),"%s/git",*dir ? dir : ".") >= (int)sizeof(candidate)) continue;
        if (stat(candidate,&other) || !S_ISREG(other.st_mode) || access(candidate,X_OK)) continue;
        // Advance through the first occurrence of each executable. A later
        // alias of an earlier shim could send a chained invocation backwards.
        size_t prior = 0;
        while (prior < used &&
               (seen[prior].device != other.st_dev || seen[prior].inode != other.st_ino)) prior++;
        if (prior < used) continue;
        seen[used++] = (struct file_identity){other.st_dev, other.st_ino};
        if (me.st_dev == other.st_dev && me.st_ino == other.st_ino) {
            passed_self = 1;
            found = 0;
            continue;
        }
        if (passed_self || !found) {
            /* Preserve the spelling of Git's path for relocatable installations. */
            if (*candidate == '/') strcpy(real,candidate);
            else if (!realpath(candidate,real)) continue;
            found=1;
            if (passed_self) break;
        }
    }
    free(seen);
    free(paths);
    if (!found) { fputs("strata: native git missing from PATH\n",stderr); return 127; }
    int i = 1;
    while (i+1 < argc && (!strcmp(argv[i],"-C") ||
           (!strcmp(argv[i],"-c") && !strncmp(argv[i+1],"checkout.workers=",17)))) i += 2;
    if (i+1 < argc && !strcmp(argv[i],"worktree") && !strcmp(argv[i+1],"add") && !getenv("STRATA_BYPASS")) {
        char *slash = strrchr(self,'/');
        if (!slash) return 126;
        *slash = '\0';
        if (snprintf(python_script,sizeof(python_script),"%s/strata.py",self) < (int)sizeof(python_script)
            && !access(python_script,X_OK)) {
            char **call = calloc((size_t)argc+3,sizeof(char *));
            if (!call) return 126;
            call[0]=python_script; call[1]="dispatch"; call[2]=real;
            for(int n=1;n<argc;n++) call[n+2]=argv[n];
            execv(python_script,call);
            free(call);
        }
    }
    argv[0]=real;
    execv(real,argv);
    perror("git"); return 126;
}
