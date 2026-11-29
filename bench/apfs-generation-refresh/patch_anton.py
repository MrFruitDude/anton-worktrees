"""Add a private benchmark callback immediately after the sealed seed is cloned."""

import sys
from pathlib import Path

p = Path(sys.argv[1]) / "src/seed.rs"
s = p.read_text()
needle = "            native::clone(&tree, &cloned, entries)?;"
assert s.count(needle) == 1
p.write_text(
    s.replace(
        needle,
        needle
        + """
            if let Some(socket) = std::env::var_os("ANTON_CAPTURE_SOCKET") {
                let mut stream = std::os::unix::net::UnixStream::connect(socket)?;
                let bytes = cloned.as_os_str().as_bytes();
                stream.write_all(&(bytes.len() as u32).to_le_bytes())?;
                stream.write_all(bytes)?;
                stream.write_all(checkout.tree.as_bytes())?;
                let mut ack = [0; 1];
                stream.read_exact(&mut ack)?;
                ensure!(ack == [1], "private capture failed");
            }""",
    )
)
