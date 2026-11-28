# Creation timestamps on APFS

The installed Git adapter now assigns a fresh creation, modification and access time to the root, nested directories, regular files, executables and symlinks in a prepared checkout. One Darwin attribute call updates all three times without following symlinks. The previous build inherited the private seed's creation time. Git continues to populate the index stat cache on its first inspection.

All 17 native Rust tests passed on the Mac mini. The installed adapter passed source, sealed-seed and external symlink target checks. An injected kernel timestamp error discarded the partial clone and stock Git completed the checkout with one registration.

Eight balanced pairs on each APFS volume timed 128 files in 32 directories, an executable and a symlink. Differences below are medians of the within-pair changes.

| Volume | Change in create time | Change in first clean status |
| --- | ---: | ---: |
| Host data volume | −1.8 ms | −0.5 ms |
| Private disk image | +8.1 ms | +1.7 ms |

One preliminary run reported an external symlink target metadata difference without identifying the field. Four later host runs with field-level checks, the image run and the installed Rust test passed. The original discrepancy remains unexplained. [Host observations](birthtime-host-apfs.json) · [Disk image observations](birthtime-image-apfs.json)
