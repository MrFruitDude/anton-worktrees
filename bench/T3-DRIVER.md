# T3 Git driver qualification on macOS

Tested the upstream T3 Git driver at `80120b1aa34a3125c05da393c8616c2076f5888d` on Apple Silicon with APFS, Homebrew Git 2.55.0, Node 25.2.1, and the source lockfile's Vitest 5.0.5.

| Run | Result | Strata seed hits |
| --- | --- | ---: |
| Unmodified driver suite with Git directly on PATH | 216 of 216 passed, including 27 worktree tests | n/a |
| Unmodified driver suite with the Strata adapter first on PATH | 216 of 216 passed, including 27 worktree tests | 0 |
| Focused test of an explicitly warmed repository through the upstream driver | 1 passed | 2 |

The full runs used the same `GitVcsDriverCore.test.ts` and `run src/vcs/GitVcsDriverCore.test.ts` arguments to the installed Vitest entry point from `apps/server`. Each run had an isolated `HOME` and a canonical `TMPDIR` under `/private/tmp`. This avoids the earlier test failure caused by APFS path alias spelling. The adapter run watched only the temporary fixture directory and enrolled 47 fixture repositories. The suite injects six test-only Git config overrides through `GIT_CONFIG_COUNT`. Strata falls back to Git for those overrides.

The focused run added one case to a temporary copy of the test file. The case moved the same six fixture settings into the isolated global Git config, keeping the driver's own Git environment settings. It explicitly registered and warmed a temporary repository and called the unchanged upstream `createWorktree` and `removeWorktree` for two attached worktrees. Both trace entries recorded seed hits. The created worktrees had the requested branches, clean status, and committed contents despite an uncommitted source edit. Editing the created checkouts left the source edit intact, and the driver removed both worktrees.

The runs used disposable repositories and state with no changes to the active T3 app, user repositories, or the upstream driver source. These results cover the Git driver on APFS. Running the full suite through the seeded path and running the full desktop app are outside this verification.
