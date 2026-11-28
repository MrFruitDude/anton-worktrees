# Linux background maintenance on registered repositories

Anton uses one Git location query during each eligible maintenance pass. It still asks Git for the current worktree list every time. The worker verifies the checkout identity before reusing the result. A changed Git pointer or a pending seed warm triggers fresh validation.

| Registered repositories | Git starts per pass, before / after | Median child CPU, before / after | Median wall, before / after |
| --- | ---: | ---: | ---: |
| 1 | 3 / 2 | 5.57 / 4.24 ms | 12.40 / 9.71 ms |
| 25 mixed entries | 78 / 55 | 132.55 / 101.11 ms | 802.26 / 527.87 ms |

Each row covers eight reversed-order pairs of release binaries on Btrfs. CPU fell in all sixteen pairs. Wall time varied on the shared host. The mixed fixture issued the same 23 worktree lists and six index queries in both arms. Captured output matched byte for byte. The native tests also cover a newly created detached worktree, queued warming, Git environment overrides, exclusions, repository replacement and an edited Git pointer.

[Reproduce the comparison](../idle_dispatch.py) · [Raw trials and executable digests](idle-dispatch-linux.json)
