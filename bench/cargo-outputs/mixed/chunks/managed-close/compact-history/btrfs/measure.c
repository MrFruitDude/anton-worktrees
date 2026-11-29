/* Read-only scoped Btrfs accounting for a disposable subvolume. */
#define _GNU_SOURCE
#include <endian.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/btrfs.h>
#include <linux/btrfs_tree.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>

#define BUFFER (256 * 1024)
#define MAX_EXTENTS 100000

static struct extent {
    uint64_t address, bytes;
    unsigned compressed;
} extents[MAX_EXTENTS];
static size_t count;
static uint64_t inline_items, inline_encoded_bytes;

static void syscheck(int status, const char *operation)
{
    if (status < 0) {
        perror(operation);
        exit(1);
    }
}

static void require(int condition, const char *message)
{
    if (!condition) {
        fprintf(stderr, "%s\n", message);
        exit(1);
    }
}

static struct btrfs_ioctl_search_args_v2 *search_buffer(void)
{
    struct btrfs_ioctl_search_args_v2 *args = calloc(1, sizeof(*args) + BUFFER);
    require(args != NULL, "could not allocate search buffer");
    args->key.max_objectid = UINT64_MAX;
    args->key.max_offset = UINT64_MAX;
    args->key.max_transid = UINT64_MAX;
    args->key.max_type = 255;
    return args;
}

static uint64_t root_tree_bytes(int fd, uint64_t id)
{
    struct btrfs_ioctl_search_args_v2 *args = search_buffer();
    args->buf_size = BUFFER;
    args->key.tree_id = BTRFS_ROOT_TREE_OBJECTID;
    args->key.min_objectid = args->key.max_objectid = id;
    args->key.min_type = args->key.max_type = BTRFS_ROOT_ITEM_KEY;
    args->key.nr_items = 1;
    syscheck(ioctl(fd, BTRFS_IOC_TREE_SEARCH_V2, args), "read private root item");
    require(args->key.nr_items == 1, "root item missing");
    struct btrfs_ioctl_search_header header;
    struct btrfs_root_item root;
    memcpy(&header, args->buf, sizeof(header));
    require(header.objectid == id && header.type == BTRFS_ROOT_ITEM_KEY &&
            header.len >= offsetof(struct btrfs_root_item, bytes_used) + sizeof(root.bytes_used),
            "invalid private root item");
    memcpy(&root.bytes_used, (const char *)args->buf + sizeof(header) +
           offsetof(struct btrfs_root_item, bytes_used), sizeof(root.bytes_used));
    free(args);
    return le64toh(root.bytes_used);
}

static void add_extent(const char *body, size_t len)
{
    const size_t inline_header = offsetof(struct btrfs_file_extent_item, disk_bytenr);
    struct btrfs_file_extent_item value = {0};
    require(len >= inline_header, "short file extent");
    if (len < sizeof(value))
        memcpy(&value, body, len);
    else
        memcpy(&value, body, sizeof(value));
    if (value.type == BTRFS_FILE_EXTENT_INLINE) {
        inline_items++;
        inline_encoded_bytes += len - inline_header;
        return;
    }
    require(len >= sizeof(value) &&
            (value.type == BTRFS_FILE_EXTENT_REG || value.type == BTRFS_FILE_EXTENT_PREALLOC),
            "unsupported file extent record");
    if (value.disk_bytenr == 0)
        return; /* Hole, no disk allocation. */
    require(count < MAX_EXTENTS, "private extent budget exceeded");
    extents[count++] = (struct extent){
        le64toh(value.disk_bytenr), le64toh(value.disk_num_bytes), value.compression != 0
    };
}

static void scan_extents(int fd, uint64_t id)
{
    struct btrfs_ioctl_search_args_v2 *args = search_buffer();
    args->key.tree_id = id;
    for (;;) {
        args->buf_size = BUFFER;
        args->key.nr_items = 512;
        syscheck(ioctl(fd, BTRFS_IOC_TREE_SEARCH_V2, args), "read private file extents");
        if (!args->key.nr_items)
            break;
        size_t offset = 0;
        struct btrfs_ioctl_search_header header;
        for (uint32_t i = 0; i < args->key.nr_items; i++) {
            require(offset <= BUFFER - sizeof(header), "search header overflow");
            memcpy(&header, (const char *)args->buf + offset, sizeof(header));
            offset += sizeof(header);
            require(header.len <= BUFFER - offset, "search body overflow");
            if (header.type == BTRFS_EXTENT_DATA_KEY)
                add_extent((const char *)args->buf + offset, header.len);
            offset += header.len;
        }
        args->key.min_objectid = header.objectid;
        args->key.min_type = header.type;
        args->key.min_offset = header.offset;
        if (header.offset < UINT64_MAX)
            args->key.min_offset++;
        else if (header.type < 255) {
            args->key.min_offset = 0;
            args->key.min_type++;
        } else if (header.objectid < UINT64_MAX) {
            args->key.min_offset = 0;
            args->key.min_type = 0;
            args->key.min_objectid++;
        } else
            break;
    }
    free(args);
}

static int by_address(const void *left, const void *right)
{
    uint64_t a = ((const struct extent *)left)->address;
    uint64_t b = ((const struct extent *)right)->address;
    return (a > b) - (a < b);
}

int main(int argc, char **argv)
{
    require(argc == 2, "usage: measure PRIVATE_SUBVOLUME");
    int fd = open(argv[1], O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    syscheck(fd, "open private subvolume");
    struct stat root_stat;
    syscheck(fstat(fd, &root_stat), "inspect selected inode");
    require(root_stat.st_ino == BTRFS_FIRST_FREE_OBJECTID, "select the root of the private subvolume");
    struct btrfs_ioctl_get_subvol_info_args subvol = {0};
    struct btrfs_ioctl_fs_info_args fs = {0};
    syscheck(ioctl(fd, BTRFS_IOC_GET_SUBVOL_INFO, &subvol), "find private subvolume");
    syscheck(ioctl(fd, BTRFS_IOC_FS_INFO, &fs), "read filesystem geometry");
    uint64_t metadata = root_tree_bytes(fd, subvol.treeid);
    scan_extents(fd, subvol.treeid);
    close(fd);
    qsort(extents, count, sizeof(extents[0]), by_address);
    uint64_t bytes = 0, compressed = 0, refs = 0;
    size_t unique = 0;
    for (size_t i = 0; i < count; i++) {
        refs += extents[i].bytes;
        if (i && extents[i - 1].address == extents[i].address) {
            require(extents[i - 1].bytes == extents[i].bytes, "inconsistent shared extent length");
            continue;
        }
        unique++;
        bytes += extents[i].bytes;
        if (extents[i].compressed)
            compressed += extents[i].bytes;
    }
    printf("{\"unique_data_bytes\":%" PRIu64 ",\"compressed_data_bytes\":%" PRIu64
           ",\"extent_reference_bytes\":%" PRIu64 ",\"extent_references\":%zu"
           ",\"unique_data_extents\":%zu,\"inline_items\":%" PRIu64
           ",\"inline_encoded_bytes\":%" PRIu64 ",\"private_tree_logical_metadata_bytes\":%" PRIu64
           ",\"nodesize\":%u,\"sectorsize\":%u}\n",
           bytes, compressed, refs, count, unique, inline_items, inline_encoded_bytes,
           metadata, fs.nodesize, fs.sectorsize);
    return 0;
}
