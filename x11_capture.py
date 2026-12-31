import ctypes
from pathlib import Path
import struct
import zlib

import numpy as np
import pygame


class XImage(ctypes.Structure):
    _fields_ = [("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int), ("format", ctypes.c_int),
                ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int), ("bitmap_unit", ctypes.c_int),
                ("bitmap_bit_order", ctypes.c_int), ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int),
                ("bytes_per_line", ctypes.c_int), ("bits_per_pixel", ctypes.c_int),
                ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong), ("blue_mask", ctypes.c_ulong),
                ("obdata", ctypes.c_void_p), ("functions", ctypes.c_void_p * 6)]


def window_surface(host, window=None):
    x, connection = host.x, host.display
    x.XGetGeometry.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), *[ctypes.POINTER(ctypes.c_uint)] * 4]
    root, xx, yy = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_int()
    width, height, border, depth = (ctypes.c_uint() for _ in range(4))
    target = window or host.parent
    if not x.XGetGeometry(connection, target, ctypes.byref(root), ctypes.byref(xx), ctypes.byref(yy),
                         ctypes.byref(width), ctypes.byref(height), ctypes.byref(border), ctypes.byref(depth)):
        raise OSError("The check window cannot be captured")
    if not 0 < width.value * height.value <= 32_000_000:
        raise OSError("Unexpected check window size")
    x.XGetImage.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                           ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong, ctypes.c_int]
    x.XGetImage.restype = ctypes.POINTER(XImage)
    x.XDestroyImage.argtypes = [ctypes.POINTER(XImage)]
    image = x.XGetImage(connection, target, 0, 0, width.value, height.value, ctypes.c_ulong(-1).value, 2)
    if not image:
        raise OSError("The check window has no visible pixels")
    try:
        info = image.contents
        if info.bits_per_pixel not in (16, 32):
            raise OSError("Unsupported check window pixel format")
        data = ctypes.string_at(info.data, info.bytes_per_line * info.height)
        dtype = np.dtype(("<" if info.byte_order == 0 else ">") + ("u4" if info.bits_per_pixel == 32 else "u2"))
        pixels = np.ndarray((info.height, info.width), dtype=dtype, buffer=data,
                            strides=(info.bytes_per_line, info.bits_per_pixel // 8))
        rgb = np.empty((info.height, info.width, 3), dtype=np.uint8)
        for index, mask in enumerate((info.red_mask, info.green_mask, info.blue_mask)):
            shift = (mask & -mask).bit_length() - 1
            rgb[:, :, index] = (((pixels & mask) >> shift) * (255 / (mask >> shift))).astype(np.uint8)
        return pygame.surfarray.make_surface(rgb.transpose(1, 0, 2))
    finally:
        x.XDestroyImage(image)


def save_png(surface, output):
    width, height = surface.get_size()
    data = pygame.image.tobytes(surface, "RGB")

    def chunk(name, payload):
        return struct.pack("!I", len(payload)) + name + payload + struct.pack("!I", zlib.crc32(name + payload) & 0xffffffff)

    scanlines = b"".join(b"\0" + data[y * width * 3:(y + 1) * width * 3] for y in range(height))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0))
    Path(output).write_bytes(png + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))


def capture(host, output):
    surface = window_surface(host)
    pixels = pygame.surfarray.array3d(surface)
    if int(pixels.max()) < 8:
        return False
    save_png(surface, output)
    return True
