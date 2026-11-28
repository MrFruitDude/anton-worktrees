# Btrfs maintenance of shared files with a partial last block

The Linux worker can skip a file that is already fully shared even when its length ends partway through a filesystem block. On 96 such files, the previous build submitted all 12,597,168 logical bytes to the kernel again. The new build submitted zero. Both builds shared every independent byte in the control.

| Median of four pairs | Previous CPU | Updated CPU | Previous elapsed | Updated elapsed |
| --- | ---: | ---: | ---: | ---: |
| Already shared | 50.2 ms | 17.9 ms | 187.9 ms | 41.3 ms |
| Independent copies | 21.4 ms | 21.2 ms | 45.2 ms | 45.4 ms |

The fixture used two native Git worktrees, deterministic unaligned file lengths and a fresh worker database for every trial. Four balanced pairs per layout ran on a shared Btrfs host. The harness checked every destination checksum and Git status. CPU includes the maintenance command and its Git children. The byte counts come from filesystem requests. Physical drive traffic was outside this measurement. [Raw observations](shared-eof.json) · [Runner](../shared_eof.py)

FIEMAP describes disk blocks, so its final extent can cover bytes beyond the file's logical end. The worker clips the extent at EOF and skips only matching shared ranges. Unknown mappings still go through Btrfs for byte comparison. [Linux FIEMAP interface](https://docs.kernel.org/filesystems/fiemap.html)
