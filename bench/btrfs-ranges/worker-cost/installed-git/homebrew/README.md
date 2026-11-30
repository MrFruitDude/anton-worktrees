# Homebrew package verification

Formula tested at `a46536cf09086fc5637888846ff05353bf25c92a` against RC7. Hosted runners installed, ran `brew test`, and uninstalled on Apple Silicon Mac, Intel Mac, x86-64 Linux, and ARM64 Linux. Each runner tapped its own checkout. [GitHub Actions run](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46334502903)

A disposable Homebrew on native x86-64 Linux (`Homebrew/brew@17fbd1a26be5a232c38ce78383adb3dd67c6eb13`) repeated tap, install, test, uninstall, and untap against both a private clone and the public two-argument tap URL. The installed command reported `strata-worktrees 0.2.0-rc.7`, with SHA-256 `4b10d92799bb12a1204d2d4942d1d6a899480b9e00387ea16e1cd0618547fbf8`, matching the x86-64 Linux musl release. The private home had no installer or systemd user files. [Release asset checksums](../release-assets.json)

- `brew fetch --all-platforms` fetched the four distinct platform archives with the public formula.
- `brew style` checked the formula and reported no offenses.
- A private formula copy with a zeroed Linux x86-64 archive SHA-256 failed `brew install` with exit 1 and a checksum error. The keg did not exist afterward.

Allocated space measured with `du -sk` on the private Linux prefix before removal. The public tap checkout used 75,964 KiB, including 22,120 KiB for `.git`. The installed keg used 3,236 KiB. These figures exclude the Homebrew distribution, package download cache, and optional Anton service state.
