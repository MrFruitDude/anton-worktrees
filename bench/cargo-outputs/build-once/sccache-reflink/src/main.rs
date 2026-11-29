//! Standalone materialization proof for one authoritative sccache Rust cache entry.
use sha2::{Digest, Sha256};
use std::fs::{self, File, OpenOptions, Permissions};
use std::io::{self, Cursor, Read, Seek, SeekFrom};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;
use zip::{CompressionMethod, ZipArchive};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const ENABLE_VERITY: libc::c_ulong = 0x40806685;
const MEASURE_VERITY: libc::c_ulong = 0xc0046686;
const READ_VERITY_METADATA: libc::c_ulong = 0xc0286687;
const FICLONE: libc::c_ulong = 0x40049409;
static TEMP_ID: AtomicU64 = AtomicU64::new(0);

#[repr(C)]
struct VerityOptions {
    version: u32,
    hash_algorithm: u32,
    block_size: u32,
    salt_size: u32,
    salt_ptr: u64,
    sig_size: u32,
    reserved_32: u32,
    sig_ptr: u64,
    reserved: [u64; 11],
}

#[repr(C)]
struct VerityDigest {
    algorithm: u16,
    size: u16,
    bytes: [u8; 32],
}

#[repr(C)]
struct VerityMetadata {
    metadata_type: u64,
    offset: u64,
    length: u64,
    buffer: u64,
    reserved: u64,
}

fn verity_metadata_size(file: &File, metadata_type: u64) -> io::Result<u64> {
    let mut chunk = [0u8; 4096];
    let mut info = VerityMetadata {
        metadata_type,
        offset: 0,
        length: chunk.len() as u64,
        buffer: chunk.as_mut_ptr() as u64,
        reserved: 0,
    };
    loop {
        let count = unsafe { libc::ioctl(file.as_raw_fd(), READ_VERITY_METADATA, &mut info) };
        if count < 0 {
            return Err(io::Error::last_os_error());
        }
        if count == 0 {
            return Ok(info.offset);
        }
        info.offset += count as u64;
        if info.offset > 1 << 20 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "verity metadata exceeds fixture bound",
            ));
        }
    }
}

fn enable_verity(file: &File) -> io::Result<()> {
    let options = VerityOptions {
        version: 1,
        hash_algorithm: 1,
        block_size: 4096,
        salt_size: 0,
        salt_ptr: 0,
        sig_size: 0,
        reserved_32: 0,
        sig_ptr: 0,
        reserved: [0; 11],
    };
    let status = unsafe { libc::ioctl(file.as_raw_fd(), ENABLE_VERITY, &options) };
    if status < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn measure_verity(file: &File) -> io::Result<[u8; 32]> {
    let mut digest = VerityDigest {
        algorithm: 0,
        size: 32,
        bytes: [0; 32],
    };
    let status = unsafe { libc::ioctl(file.as_raw_fd(), MEASURE_VERITY, &mut digest) };
    if status < 0 {
        return Err(io::Error::last_os_error());
    }
    if digest.algorithm != 1 || digest.size != 32 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "unexpected fs-verity digest",
        ));
    }
    Ok(digest.bytes)
}

fn hex(data: &[u8]) -> String {
    data.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn sha_file(file: &mut File) -> io::Result<String> {
    file.seek(SeekFrom::Start(0))?;
    let mut hasher = Sha256::new();
    io::copy(file, &mut hasher)?;
    Ok(hex(&hasher.finalize()))
}

struct Temporary {
    path: PathBuf,
    file: File,
}

impl Temporary {
    fn create(parent: &Path) -> io::Result<Self> {
        let id = TEMP_ID.fetch_add(1, Ordering::Relaxed);
        let path = parent.join(format!(".tmp-{}-{id}", std::process::id()));
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&path)?;
        Ok(Self { path, file })
    }

    fn publish(self, path: &Path) -> io::Result<()> {
        fs::rename(&self.path, path)
    }
}

impl Drop for Temporary {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}

struct Authority {
    key: String,
    archive: Vec<u8>,
    member: String,
    expected: String,
    length: u64,
    mode: u32,
}

impl Authority {
    fn decode(&self, file: &mut File) -> Result<()> {
        let mut archive = ZipArchive::new(Cursor::new(&self.archive))?;
        let entry = archive.by_name(&self.member)?;
        if entry.compression() != CompressionMethod::Stored {
            return Err("unexpected sccache ZIP method".into());
        }
        if entry.unix_mode().map(|mode| mode & 0o777) != Some(self.mode) {
            return Err("unexpected compiler output mode".into());
        }
        let mut decoder = zstd::stream::read::Decoder::new(entry)?.take(self.length + 1);
        if io::copy(&mut decoder, file)? != self.length {
            return Err("unexpected expanded object length".into());
        }
        Ok(())
    }

    fn normal(&self, output: &Path) -> Result<()> {
        let mut pending = Temporary::create(output.parent().unwrap())?;
        self.decode(&mut pending.file)?;
        pending
            .file
            .set_permissions(Permissions::from_mode(self.mode))?;
        pending.publish(output)?;
        Ok(())
    }

    fn verify(&self, file: &mut File) -> Result<()> {
        if file.metadata()?.len() != self.length || sha_file(file)? != self.expected {
            return Err("object digest or length differs from authoritative bytes".into());
        }
        Ok(())
    }
}

#[derive(Clone, Copy)]
enum Validation {
    Size,
    Sha256,
}

struct Seal {
    key: String,
    member: String,
    path: PathBuf,
    verity: [u8; 32],
}

impl Seal {
    fn populate(authority: &Authority, directory: &Path) -> Result<Self> {
        let path = directory.join(format!("{}-{}", authority.key, authority.member));
        let mut pending = Temporary::create(directory)?;
        authority.decode(&mut pending.file)?;
        authority.verify(&mut pending.file)?;
        pending.file.sync_all()?;
        // All write handles must close before enabling fs-verity.
        let held_name = pending.path.clone();
        // Replace this temporary's writer with a read-only handle before sealing.
        pending.file = File::open(&held_name)?;
        enable_verity(&pending.file)?;
        let verity = measure_verity(&pending.file)?;
        pending.file.sync_all()?;
        pending.publish(&path)?;
        File::open(directory)?.sync_all()?;
        Ok(Self {
            key: authority.key.clone(),
            member: authority.member.clone(),
            path,
            verity,
        })
    }

    fn clone_verified(
        &self,
        authority: &Authority,
        output: &Path,
        validation: Validation,
    ) -> Result<()> {
        if self.key != authority.key || self.member != authority.member {
            return Err("donor does not belong to the authoritative key and object".into());
        }
        let donor = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW)
            .open(&self.path)?;
        if !donor.metadata()?.is_file() || measure_verity(&donor)? != self.verity {
            return Err("donor seal mismatch".into());
        }
        let mut pending = Temporary::create(output.parent().unwrap())?;
        let status = unsafe { libc::ioctl(pending.file.as_raw_fd(), FICLONE, donor.as_raw_fd()) };
        if status < 0 {
            return Err(io::Error::last_os_error().into());
        }
        if pending.file.metadata()?.ino() == donor.metadata()?.ino() {
            return Err("output and donor share an inode".into());
        }
        if pending.file.metadata()?.len() != authority.length {
            return Err("cloned output length differs from the stored object".into());
        }
        if matches!(validation, Validation::Sha256) {
            authority.verify(&mut pending.file)?;
        }
        pending
            .file
            .set_permissions(Permissions::from_mode(authority.mode))?;
        pending.publish(output)?;
        Ok(())
    }
}

fn timed<T>(kind: &str, f: impl FnOnce() -> Result<T>) -> Result<T> {
    let start = Instant::now();
    let value = f()?;
    println!("time\t{kind}\t{:.3}", start.elapsed().as_secs_f64() * 1000.);
    Ok(value)
}

fn materialize(
    authority: &Authority,
    seal: Option<&Seal>,
    output: &Path,
    validation: Validation,
) -> Result<bool> {
    let error = match seal {
        None => "donor absent".to_owned(),
        Some(seal) => match seal.clone_verified(authority, output, validation) {
            Ok(()) => return Ok(true),
            Err(error) => error.to_string(),
        },
    };
    println!("fallback\t{error}");
    authority.normal(output)?;
    Ok(false)
}

fn populate_or_extract(
    authority: &Authority,
    directory: &Path,
    output: &Path,
) -> Result<Option<Seal>> {
    let seal = match timed("expanded_population", || {
        Seal::populate(authority, directory)
    }) {
        Ok(seal) => seal,
        Err(error) => {
            println!("fallback\tpopulation: {error}");
            authority.normal(output)?;
            return Ok(None);
        }
    };
    if timed("first_clone_sealed_size_only", || {
        materialize(authority, Some(&seal), output, Validation::Size)
    })? {
        Ok(Some(seal))
    } else {
        Ok(None)
    }
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() != 10 {
        return Err("expected KEY ARCHIVE ARCHIVE_SHA MEMBER OBJECT_SHA OBJECT_LEN OCTAL_MODE PRIVATE_DIR OTHER_FS_DIR".into());
    }
    let archive_path = Path::new(&args[2]);
    let work = Path::new(&args[8]);
    let other = Path::new(&args[9]);
    assert!(args[1].len() == 64 && args[1].bytes().all(|b| b.is_ascii_hexdigit()));
    assert_eq!(archive_path.file_name().unwrap(), args[1].as_str());
    assert!(Path::new(&args[4]).file_name().unwrap() == args[4].as_str());
    assert_eq!(fs::metadata(work)?.mode() & 0o777, 0o700);
    assert_eq!(fs::metadata(other)?.mode() & 0o777, 0o700);
    let length: u64 = args[6].parse()?;
    assert!(length > 0 && length <= 64 << 20);
    let archive = timed("authoritative_input_load_and_verify", || {
        let data = fs::read(archive_path)?;
        if hex(&Sha256::digest(&data)) != args[3] {
            return Err("pinned archive digest mismatch".into());
        }
        Ok(data)
    })?;
    let authority = Authority {
        key: args[1].clone(),
        archive,
        member: args[4].clone(),
        expected: args[5].clone(),
        length,
        mode: u32::from_str_radix(&args[7], 8)?,
    };
    let ordinary = work.join("ordinary");
    let first = work.join("first");
    let second = work.join("second");
    timed("ordinary_first", || authority.normal(&ordinary))?;
    authority.verify(&mut File::open(&ordinary)?)?;
    let cold_start = Instant::now();
    let seal = populate_or_extract(&authority, work, &first)?
        .ok_or("native Btrfs sidecar did not seal and clone")?;
    println!(
        "time\tcold_expanded_hit_total\t{:.3}",
        cold_start.elapsed().as_secs_f64() * 1000.
    );
    authority.verify(&mut File::open(&first)?)?;
    let stats = fs::metadata(&seal.path)?;
    let donor = File::open(&seal.path)?;
    let merkle = verity_metadata_size(&donor, 1)?;
    let descriptor = verity_metadata_size(&donor, 2)?;
    println!(
        "retained\t{}\t{}\t{merkle}\t{descriptor}",
        stats.len(),
        stats.blocks() * 512
    );
    assert_ne!(stats.ino(), fs::metadata(&first)?.ino());
    assert!(
        OpenOptions::new().write(true).open(&seal.path).is_err(),
        "sealed donor accepted writes"
    );
    let sealed_output = work.join("sealed-output");
    for index in 0..6 {
        for step in 0..3 {
            match (index + step) % 3 {
                0 => {
                    let start = Instant::now();
                    timed("ordinary_repeat", || authority.normal(&ordinary))?;
                    authority.verify(&mut File::open(&ordinary)?)?;
                    println!(
                        "time\tordinary_repeat_with_sha\t{:.3}",
                        start.elapsed().as_secs_f64() * 1000.
                    );
                }
                1 => {
                    assert!(timed("verified_clone_repeat", || materialize(
                        &authority,
                        Some(&seal),
                        &second,
                        Validation::Sha256,
                    ))?);
                    assert_eq!(fs::metadata(&second)?.mode() & 0o777, authority.mode);
                }
                _ => {
                    assert!(timed("sealed_size_only_clone_repeat", || materialize(
                        &authority,
                        Some(&seal),
                        &sealed_output,
                        Validation::Size,
                    ))?);
                    authority.verify(&mut File::open(&sealed_output)?)?;
                    assert_eq!(fs::metadata(&sealed_output)?.mode() & 0o777, authority.mode);
                }
            }
        }
    }
    assert_ne!(fs::metadata(&first)?.ino(), fs::metadata(&second)?.ino());
    let fiemap = Command::new("/usr/bin/filefrag")
        .arg("-v")
        .arg(&seal.path)
        .arg(&second)
        .output()?;
    assert!(fiemap.status.success());
    assert!(
        String::from_utf8(fiemap.stdout)?
            .lines()
            .filter(|line| line.contains("shared"))
            .count()
            >= 2
    );
    println!("check\tshared_extents\tpass");
    let edited = File::options().write(true).open(&first)?;
    edited.set_len(11)?;
    assert!(authority.verify(&mut File::open(&first)?).is_err());
    authority.verify(&mut File::open(&second)?)?;
    authority.verify(&mut File::open(&seal.path)?)?;
    assert!(materialize(
        &authority,
        Some(&seal),
        &first,
        Validation::Sha256
    )?);
    authority.verify(&mut File::open(&first)?)?;
    println!("check\tprivate_write_isolation\tpass");

    let cross_fs = other.join("copy");
    assert_ne!(fs::metadata(work)?.dev(), fs::metadata(other)?.dev());
    assert!(!materialize(
        &authority,
        Some(&seal),
        &cross_fs,
        Validation::Sha256
    )?);
    authority.verify(&mut File::open(&cross_fs)?)?;
    println!("check\tunsupported_fallback\tpass");

    let no_seal = other.join("no-seal");
    assert!(populate_or_extract(&authority, other, &no_seal)?.is_none());
    authority.verify(&mut File::open(&no_seal)?)?;
    println!("check\tunsupported_population_fallback\tpass");

    fs::remove_file(&seal.path)?;
    assert!(!materialize(
        &authority,
        Some(&seal),
        &first,
        Validation::Sha256
    )?);
    authority.verify(&mut File::open(&first)?)?;
    println!("check\tabsent_fallback\tpass");
    fs::write(&seal.path, b"unexpected replacement")?;
    // Give the wrong bytes a real verity seal, so digest mismatch is exercised.
    let replaced = File::open(&seal.path)?;
    enable_verity(&replaced)?;
    assert_ne!(measure_verity(&replaced)?, seal.verity);
    assert!(!materialize(
        &authority,
        Some(&seal),
        &first,
        Validation::Sha256
    )?);
    authority.verify(&mut File::open(&first)?)?;
    println!("check\tcorrupt_fallback\tpass");
    Ok(())
}
