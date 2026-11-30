class AntonWorktrees < Formula
  desc "Share identical Git worktree data on Btrfs and APFS"
  homepage "https://github.com/MrFruitDude/anton-worktrees"
  version "0.2.0-rc.7"
  license "MIT"

  on_macos do
    on_arm do
      url "https://github.com/MrFruitDude/anton-worktrees/releases/download/v0.2.0-rc.7/anton-worktrees-aarch64-apple-darwin.tar.gz"
      sha256 "049a2ed918d9c1bfe87118f5f96c077641d5a193ae903c6f3e4a7c2d8dbf0e8a"
    end
    on_intel do
      url "https://github.com/MrFruitDude/anton-worktrees/releases/download/v0.2.0-rc.7/anton-worktrees-x86_64-apple-darwin.tar.gz"
      sha256 "b694be43414c8b7cae27eda139b0c2c0ecb64921989942c49be8303b9557df73"
    end
  end

  on_linux do
    on_arm do
      url "https://github.com/MrFruitDude/anton-worktrees/releases/download/v0.2.0-rc.7/anton-worktrees-aarch64-unknown-linux-musl.tar.gz"
      sha256 "9c366955c571309878037ce223e2c80cf0fa55ec4ec27af0fadf73dd3cfe5b2f"
    end
    on_intel do
      url "https://github.com/MrFruitDude/anton-worktrees/releases/download/v0.2.0-rc.7/anton-worktrees-x86_64-unknown-linux-musl.tar.gz"
      sha256 "70f32cea6d7771b341ebd8239756cae10a033892b84f41919ffc30bf436c666e"
    end
  end

  def install
    bin.install "strata-worktrees" => "anton-worktrees"
  end

  def caveats
    <<~EOS
      Activate user maintenance with
        #{opt_bin}/anton-worktrees install
    EOS
  end

  test do
    assert_equal "strata-worktrees #{version}", shell_output("#{bin}/anton-worktrees --version").strip
  end
end
