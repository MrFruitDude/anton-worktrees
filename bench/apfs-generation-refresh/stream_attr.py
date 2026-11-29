import ctypes, os, struct, sys

lib = ctypes.CDLL(None, use_errno=True)
mask = 0x80080002
attrs = struct.pack("=HH5I", 5, 0, mask, 0, 0, 0, 0x100)


def stream_facts(fd):
    buf = ctypes.create_string_buffer(64)
    if lib.fgetattrlist(fd, attrs, buf, len(buf), 0x20):
        return None
    size, common, _, _, _, fork, dev, gen, stream = struct.unpack_from("=8IQ", buf.raw)
    if (size, common, fork) != (40, mask, 0x100) or not gen or not stream:
        return None
    return dev, gen, stream


if __name__ == "__main__":
    with open(sys.argv[1], "rb") as f:
        print(stream_facts(f.fileno()), os.fstat(f.fileno()).st_dev)
