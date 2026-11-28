#include <string.h>

int transfer(int clone, const char *source, const char *destination);
void report_io(void);

int main(int argc, char **argv) {
    if (argc < 4 || argc % 2) return 2;
    int clone = !strcmp(argv[1], "clone");
    for (int i = 2; i < argc; i += 2)
        if (transfer(clone, argv[i], argv[i + 1])) return 1;
    report_io();
    return 0;
}
