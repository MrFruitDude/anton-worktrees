use super::managed_close::FileIdentity;
use serde::{Deserialize, Serialize};
use std::fs::File;
use std::os::fd::AsRawFd;

#[derive(Debug, Deserialize, Serialize)]
pub(crate) struct Proof {
    pub(super) byte_sha256: [u8; 32],
    pub(super) verity_sha256: [u8; 32],
    pub(super) identity: FileIdentity,
}

#[repr(C)]
struct DigestHeader {
    algorithm: u16,
    size: u16,
}

#[repr(C)]
struct DigestBuffer {
    header: DigestHeader,
    bytes: [u8; 64],
}

pub(super) fn measure(file: &File) -> Option<[u8; 32]> {
    // The ioctl's encoded argument size is the header. The digest bytes follow
    // it as a flexible array sized by the supplied capacity.
    let request = libc::_IOWR::<DigestHeader>(u32::from(b'f'), 134);
    let mut out = DigestBuffer {
        header: DigestHeader {
            algorithm: 0,
            size: 64,
        },
        bytes: [0; 64],
    };
    let rc = unsafe { libc::ioctl(file.as_raw_fd(), request, &mut out) };
    if rc == 0 && out.header.algorithm == 1 && out.header.size == 32 {
        out.bytes[..32].try_into().ok()
    } else {
        None
    }
}
