"""Read the filesystem's persistent volume identifier from an open descriptor."""

import ctypes
import struct

lib = ctypes.CDLL(None, use_errno=True)
returned = 0x80000000
volume_uuid = 0x00040000
attributes = struct.pack("=HH5I", 5, 0, returned, returned | volume_uuid, 0, 0, 0)


def volume(fd):
    buf = ctypes.create_string_buffer(40)
    if lib.fgetattrlist(fd, attributes, buf, len(buf), 0):
        raise OSError(ctypes.get_errno(), "volume UUID")
    length, common, vol, directory, file, extended = struct.unpack_from("=6I", buf)
    if (length, common, vol, directory, file, extended) != (
        40,
        returned,
        volume_uuid,
        0,
        0,
        0,
    ):
        raise ValueError((length, common, vol, directory, file, extended))
    return buf.raw[24:40]
