//! Qualification program for the cost of three APFS metadata updates.
use anyhow::{bail, ensure, Result};
use std::ffi::CStr;
use std::os::fd::{AsRawFd, BorrowedFd};
use std::path::Path;
use std::sync::OnceLock;
use std::time::Instant;

mod walk;

#[derive(Clone, Copy, PartialEq)]
enum Operation {
    All,
    Times,
    Flags,
}

static OP: OnceLock<Operation> = OnceLock::new();

fn check(result: libc::c_int) -> Result<()> {
    if result == 0 {
        Ok(())
    } else {
        Err(std::io::Error::last_os_error().into())
    }
}

fn unseal_and_stamp(
    parent: BorrowedFd<'_>,
    name: &CStr,
    flags: u32,
    now: libc::timespec,
) -> Result<()> {
    #[repr(C, packed(4))]
    struct Attributes {
        times: [libc::timespec; 3],
        flags: u32,
    }
    let all = Attributes {
        times: [now; 3],
        flags,
    };
    let times = [now; 3];
    let time_bits = libc::ATTR_CMN_CRTIME | libc::ATTR_CMN_MODTIME | libc::ATTR_CMN_ACCTIME;
    let (bits, buffer, size) = match OP.get().unwrap() {
        Operation::All => (
            time_bits | libc::ATTR_CMN_FLAGS,
            std::ptr::from_ref(&all).cast::<u8>(),
            size_of_val(&all),
        ),
        Operation::Times => (time_bits, times.as_ptr().cast::<u8>(), size_of_val(&times)),
        Operation::Flags => (
            libc::ATTR_CMN_FLAGS,
            std::ptr::from_ref(&flags).cast::<u8>(),
            size_of_val(&flags),
        ),
    };
    let mut list = libc::attrlist {
        bitmapcount: libc::ATTR_BIT_MAP_COUNT,
        reserved: 0,
        commonattr: bits,
        volattr: 0,
        dirattr: 0,
        fileattr: 0,
        forkattr: 0,
    };
    // setattrlistat consumes the attribute values as input.
    check(unsafe {
        libc::setattrlistat(
            parent.as_raw_fd(),
            name.as_ptr(),
            std::ptr::from_mut(&mut list).cast(),
            buffer.cast_mut().cast(),
            size,
            libc::FSOPT_NOFOLLOW,
        )
    })
}

fn main() -> Result<()> {
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    ensure!(args.len() == 2, "usage: measure all|times|flags directory");
    let op = match args[0].to_str() {
        Some("all") => Operation::All,
        Some("times") => Operation::Times,
        Some("flags") => Operation::Flags,
        _ => bail!("unknown operation"),
    };
    OP.set(op).ok().unwrap();
    let timer = Instant::now();
    walk::prepare(Path::new(&args[1]))?;
    println!("{}", timer.elapsed().as_nanos());
    Ok(())
}
