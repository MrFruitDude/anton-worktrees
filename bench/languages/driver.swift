#if os(Linux)
import Glibc
#else
import Darwin
#endif

struct SystemError: Error {
    let operation: String
    let code: Int32
}

func checked(_ result: Int32, _ operation: String) throws -> Int32 {
    guard result >= 0 else { throw SystemError(operation: operation, code: errno) }
    return result
}

func transfer(clone: Bool, source: String, target: String) throws {
    let input = try checked(open(source, O_RDONLY), "open source")
    defer { close(input) }
    var info = stat()
    _ = try checked(fstat(input, &info), "fstat")
    #if os(Linux)
    let output = try checked(open(target, O_WRONLY | O_CREAT | O_EXCL, 0o600), "open target")
    #else
    if clone {
        _ = try checked(clonefile(source, target, 0), "clonefile")
    }
    let output = try checked(open(target, O_WRONLY | (clone ? 0 : O_CREAT | O_EXCL), 0o600), "open target")
    #endif
    do {
        #if os(Linux)
        if clone {
            _ = try checked(benchmarkFiclone(output, input), "FICLONE")
        }
        #endif
        if !clone {
            var buffer = [UInt8](repeating: 0, count: 65536)
            try buffer.withUnsafeMutableBytes { bytes in
                while true {
                    let count = read(input, bytes.baseAddress!, bytes.count)
                    if count == 0 { break }
                    if count < 0 {
                        if errno == EINTR { continue }
                        throw SystemError(operation: "read", code: errno)
                    }
                    var offset = 0
                    while offset < count {
                        let written = write(output, bytes.baseAddress!.advanced(by: offset), count - offset)
                        if written < 0 && errno == EINTR { continue }
                        guard written > 0 else {
                            throw SystemError(operation: "write", code: written == 0 ? EIO : errno)
                        }
                        offset += written
                    }
                }
            }
        }
        _ = try checked(fchmod(output, info.st_mode & 0o777), "fchmod")
        #if os(Linux)
        let times = [timespec(tv_sec: 0, tv_nsec: Int(benchmarkUtimeOmit())), info.st_mtim]
        #else
        let times = [timespec(tv_sec: 0, tv_nsec: Int(UTIME_OMIT)), info.st_mtimespec]
        #endif
        _ = try checked(futimens(output, times), "futimens")
        _ = try checked(fsync(output), "fsync")
    } catch {
        close(output)
        throw error
    }
    _ = try checked(close(output), "close target")
}

func reportIO() throws {
    #if os(Linux)
    let fd = try checked(open("/proc/self/io", O_RDONLY), "open /proc/self/io")
    defer { close(fd) }
    var buffer = [UInt8](repeating: 0, count: 1024)
    while true {
        let count = read(fd, &buffer, buffer.count)
        if count == 0 { break }
        if count < 0 {
            if errno == EINTR { continue }
            throw SystemError(operation: "read /proc/self/io", code: errno)
        }
        print(String(decoding: buffer.prefix(count), as: UTF8.self), terminator: "")
    }
    #else
    var usage = rusage_info_v2()
    let status = withUnsafeMutablePointer(to: &usage) {
        UnsafeMutableRawPointer($0).assumingMemoryBound(to: rusage_info_t?.self).withMemoryRebound(to: rusage_info_t?.self, capacity: 1) {
            proc_pid_rusage(getpid(), RUSAGE_INFO_V2, $0)
        }
    }
    _ = try checked(status, "proc_pid_rusage")
    print("read_bytes: \(usage.ri_diskio_bytesread)\nwrite_bytes: \(usage.ri_diskio_byteswritten)")
    #endif
}

let args = CommandLine.arguments
guard args.count >= 4, args.count.isMultiple(of: 2), ["copy", "clone"].contains(args[1]) else { exit(2) }
do {
    for index in stride(from: 2, to: args.count, by: 2) {
        try transfer(clone: args[1] == "clone", source: args[index], target: args[index + 1])
    }
    try reportIO()
} catch {
    let message = "\(error)\n"
    _ = message.withCString { write(STDERR_FILENO, $0, strlen($0)) }
    exit(1)
}
