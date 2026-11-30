use super::{PackOutput, PAGE};
use anyhow::{ensure, Context, Result};
use std::collections::VecDeque;
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::mem::MaybeUninit;
use std::os::fd::AsRawFd;
use std::os::unix::fs::FileExt;
use std::path::Path;

const BTRFS_MAGIC: u32 = 0x9123_683e;
const FICLONE: libc::c_ulong = 0x4004_9409;
const FICLONERANGE: libc::c_ulong = 0x4020_940d;
const FRAME_CACHE: usize = 8;

#[repr(C)]
struct CloneRange {
    source_fd: i64,
    source_offset: u64,
    source_length: u64,
    destination_offset: u64,
}

fn clone_range(
    source: &File,
    source_offset: u64,
    length: u64,
    destination: &File,
    destination_offset: u64,
) -> io::Result<()> {
    let range = CloneRange {
        source_fd: i64::from(source.as_raw_fd()),
        source_offset,
        source_length: length,
        destination_offset,
    };
    if unsafe { libc::ioctl(destination.as_raw_fd(), FICLONERANGE, &range) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

pub(super) struct CloneLayout<'a> {
    file: &'a mut File,
    scratch: &'a Path,
    offset: u64,
    pending: Vec<u8>,
    frames: VecDeque<(u64, [u8; PAGE])>,
    reuse_frames: bool,
    readback: bool,
}

impl<'a> CloneLayout<'a> {
    pub(super) fn new(file: &'a mut File, scratch: &'a Path, readback: bool) -> Result<Self> {
        let mut fs = MaybeUninit::<libc::statfs>::uninit();
        if unsafe { libc::fstatfs(file.as_raw_fd(), fs.as_mut_ptr()) } != 0 {
            return Err(io::Error::last_os_error().into());
        }
        let fs = unsafe { fs.assume_init() };
        ensure!(
            fs.f_type as u32 == BTRFS_MAGIC && fs.f_bsize == PAGE as _,
            "--clone-layout and --pack-readback require a Btrfs output with 4 KiB blocks"
        );
        Ok(Self {
            file,
            scratch,
            offset: 0,
            pending: Vec::with_capacity(PAGE),
            frames: VecDeque::with_capacity(FRAME_CACHE),
            reuse_frames: true,
            readback,
        })
    }

    fn append_clone(&mut self, source_offset: u64) -> io::Result<()> {
        clone_range(
            self.file,
            source_offset,
            PAGE as u64,
            self.file,
            self.offset,
        )?;
        self.offset += PAGE as u64;
        self.file.seek(SeekFrom::Start(self.offset))?;
        Ok(())
    }

    fn drain_frame(&mut self) -> io::Result<()> {
        let full_page = self.pending.len() == PAGE;
        if full_page && self.reuse_frames {
            if let Some((address, _)) = self
                .frames
                .iter()
                .find(|(_, bytes)| bytes.as_slice() == self.pending)
            {
                match self.append_clone(*address) {
                    Ok(()) => {
                        self.pending.clear();
                        return Ok(());
                    }
                    Err(error)
                        if matches!(
                            error.raw_os_error(),
                            Some(libc::EINVAL | libc::EOPNOTSUPP | libc::EXDEV)
                        ) =>
                    {
                        // Btrfs can reject same-inode remaps for specific layouts.
                        // Framing reuse is optional, unlike cloning the asset data.
                        self.reuse_frames = false;
                        self.frames.clear();
                    }
                    Err(error) => return Err(error),
                }
            }
        }

        self.file.write_all(&self.pending)?;
        if full_page && self.reuse_frames {
            if self.frames.len() == FRAME_CACHE {
                self.frames.pop_front();
            }
            let bytes = self.pending.as_slice().try_into().unwrap();
            self.frames.push_back((self.offset, bytes));
        }
        self.offset += self.pending.len() as u64;
        self.pending.clear();
        Ok(())
    }
}

impl Write for CloneLayout<'_> {
    fn write(&mut self, mut bytes: &[u8]) -> io::Result<usize> {
        let length = bytes.len();
        while !bytes.is_empty() {
            let room = PAGE - (self.offset as usize % PAGE) - self.pending.len();
            let amount = room.min(bytes.len());
            let (part, remaining) = bytes.split_at(amount);
            self.pending.extend_from_slice(part);
            bytes = remaining;
            if amount == room {
                self.drain_frame()?;
            }
        }
        Ok(length)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.drain_frame()?;
        self.file.flush()
    }
}

impl PackOutput for CloneLayout<'_> {
    fn source(&self, path: &Path) -> Result<File> {
        let source = File::open(path)?;
        ensure!(
            source.metadata()?.is_file(),
            "expected a regular input file"
        );
        if self.readback {
            return Ok(source);
        }
        // A dedicated anonymous inode pins the source bytes for hashing and
        // cloning. Later writes to the original path won't alter this view.
        let pinned = tempfile::tempfile_in(self.scratch)?;
        let status = unsafe { libc::ioctl(pinned.as_raw_fd(), FICLONE, source.as_raw_fd()) };
        if status != 0 {
            return Err(io::Error::last_os_error()).context("FICLONE source snapshot");
        }
        Ok(pinned)
    }

    fn put_span(&mut self, source: &File, offset: u64, bytes: &[u8]) -> Result<()> {
        self.clone_span(source, offset, bytes.len())
    }

    fn reads_staged_pack(&self) -> bool {
        self.readback
    }

    fn clone_span(&mut self, source: &File, offset: u64, length: usize) -> Result<()> {
        ensure!(
            self.pending.is_empty()
                && self.offset.is_multiple_of(PAGE as u64)
                && offset.is_multiple_of(PAGE as u64)
                && length.is_multiple_of(PAGE),
            "unaligned pack data span"
        );
        let length = length as u64;
        clone_range(source, offset, length, self.file, self.offset)
            .context("FICLONERANGE pack span")?;
        self.offset += length;
        self.file.seek(SeekFrom::Start(self.offset))?;
        Ok(())
    }

    fn staged_reader(&mut self, offset: u64) -> Result<Box<dyn Read + '_>> {
        self.flush()?;
        ensure!(offset <= self.offset, "staged position exceeds pack length");
        Ok(Box::new(StagedReader {
            file: self.file,
            offset,
            end: self.offset,
        }))
    }
}

struct StagedReader<'a> {
    file: &'a File,
    offset: u64,
    end: u64,
}

impl Read for StagedReader<'_> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let available = (self.end - self.offset).min(buffer.len() as u64) as usize;
        let read = self.file.read_at(&mut buffer[..available], self.offset)?;
        self.offset += read as u64;
        Ok(read)
    }
}
