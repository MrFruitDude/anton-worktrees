// Private T3 benchmark client. Post-checkout notifications run serially in the service.
use std::io::{self, Read, Write};
use std::net::Shutdown;
use std::os::unix::{ffi::OsStrExt, net::UnixStream};
use std::path::PathBuf;
use std::time::Duration;

fn main() -> io::Result<()> {
    let state = PathBuf::from(std::env::var_os("STRATA_HOME").ok_or(io::ErrorKind::NotFound)?);
    let root = state.parent().ok_or(io::ErrorKind::InvalidInput)?;
    if !root.join("receipt.json").try_exists()? {
        return Ok(());
    }
    let parent = root.join("profile/worktrees/fixture");
    let mut destinations = std::env::args_os()
        .skip(1)
        .map(PathBuf::from)
        .filter(|p| p.parent() == Some(&parent));
    let destination = destinations.next().ok_or(io::ErrorKind::InvalidInput)?;
    if destinations.next().is_some() {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let name = destination.file_name().ok_or(io::ErrorKind::InvalidInput)?;
    let mut stream = UnixStream::connect(root.join("handoff.sock"))?;
    let timeout = Some(Duration::from_secs(35));
    stream.set_read_timeout(timeout)?;
    stream.set_write_timeout(timeout)?;
    stream.write_all(name.as_bytes())?;
    stream.shutdown(Shutdown::Write)?;
    let mut status = Vec::new();
    stream.take(3).read_to_end(&mut status)?;
    if status != b"0\n" {
        return Err(io::Error::other("checkout verification failed"));
    }
    Ok(())
}
