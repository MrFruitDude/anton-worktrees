# Background CPU in registered Linux repositories

Across eight reversed-order pairs, the worker used 32% less median CPU with one ordinary repository and 27% less with 25 mixed registrations. The new path checks the linked-worktree administration directory on each maintenance pass after Git resolves the repository location. When the system Git is in use, the main checkout is conventional and the directory is absent, the worker can finish its ordinary idle check without starting Git again. Existing directories, alternate Git wrappers and uncertain filesystem results take the full enumeration path. [Git repository layout](https://git-scm.com/docs/gitrepository-layout)

| Repositories | Git starts per pass, RC3 / new | Median process CPU | Median elapsed |
| --- | ---: | ---: | ---: |
| 1 | 2 / 1 | 3.19 / 2.16 ms | 3.39 / 2.36 ms |
| 25 mixed | 55 / 35 | 87.07 / 63.85 ms | 152.98 / 132.45 ms |

Both executables produced identical reports, including the same three processed linked-worktree repositories in the mixed case. The seven additional layout controls covered a missing index, ordinary checkout, empty or dangling admin entry, alternate Git wrapper, locked detached worktree and subsequent removal. An additional native test checked discovery on the next pass after a real Git worktree creation. Thirty Rust tests passed on Linux Btrfs. These measurements cover background passes with disposable registrations on a shared Linux host. [Paired results and binary hashes](timings.json) · [Layout controls](layout.json)

Build the release binaries at the [RC3 tag](https://github.com/MrFruitDude/anton-worktrees/tree/v0.2.0-rc.3) and [candidate commit](https://github.com/MrFruitDude/anton-worktrees/commit/8cbbb4a5b1c7c74532caa83612a82cd9e61a34a9), then run the two comparisons on a private Btrfs directory.

```sh
python3 bench/idle_dispatch.py "$RC3" "$CANDIDATE" "$SCRATCH" --pairs 8
python3 bench/results/idle-single-linux/layout.py "$RC3" "$CANDIDATE" "$SCRATCH"
```
