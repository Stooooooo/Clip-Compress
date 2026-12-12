"""Display an FFmpeg frame using Windows bitmap scaling and Tk photo images."""

import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import struct
import zlib

from media import MediaError


gdi = c.windll.gdi32
ptr, integer = c.c_void_p, c.c_int


def signature(name, result, *arguments):
    function = getattr(gdi, name)
    function.restype = result
    function.argtypes = arguments
    return function


create_dc = signature('CreateCompatibleDC', ptr, ptr)
delete_dc = signature('DeleteDC', integer, ptr)
create_bitmap = signature('CreateDIBSection', ptr, ptr, c.c_char_p, c.c_uint, c.POINTER(ptr), ptr, c.c_ulong)
select = signature('SelectObject', ptr, ptr, ptr)
delete = signature('DeleteObject', integer, ptr)
stretch_mode = signature('SetStretchBltMode', integer, ptr, integer)
brush_origin = signature('SetBrushOrgEx', integer, ptr, integer, integer, ptr)
stretch = signature('StretchDIBits', integer, ptr, *([integer] * 8), c.c_char_p, c.c_char_p, c.c_uint, c.c_ulong)


user = c.windll.user32
user.GetWindowLongW.argtypes = [w.HWND, integer]
user.SetWindowLongW.argtypes = [w.HWND, integer, w.LONG]
user.UpdateLayeredWindow.argtypes = [w.HWND, w.HDC, c.POINTER(w.POINT), c.POINTER(w.SIZE), w.HDC,
                                     c.POINTER(w.POINT), w.COLORREF, c.c_char_p, w.DWORD]


def enable_preview_layer(hwnd):
    extended_style, layered, click_through = -20, 0x80000, 0x20
    style = user.GetWindowLongW(hwnd, extended_style)
    user.SetWindowLongW(hwnd, extended_style, style | layered | click_through)


def paint_preview_layer(hwnd, width, height, pixels):
    header = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0, len(pixels), 0, 0, 0, 0)
    dc = create_dc(None)
    if not dc:
        return
    buffer = ptr()
    bitmap = create_bitmap(dc, header, 0, c.byref(buffer), None, 0)
    if not bitmap:
        delete_dc(dc)
        return
    previous = select(dc, bitmap)
    try:
        c.memmove(buffer, bytes(pixels), len(pixels))
        blend = bytes((0, 0, 255, 1))  # Use the premultiplied alpha in each pixel.
        user.UpdateLayeredWindow(hwnd, None, None, c.byref(w.SIZE(width, height)), dc,
                                 c.byref(w.POINT()), 0, blend, 2)
    finally:
        select(dc, previous)
        delete(bitmap)
        delete_dc(dc)


class Cutout:
    def __init__(self, path):
        data = path.read_bytes()
        self.width, self.height, self.collar = struct.unpack_from('<HHH', data)
        pixels = zlib.decompress(data[6:])
        split = self.width*self.collar*4
        self.parts = []
        for height, colors in ((self.collar, pixels[:split]), (self.height-self.collar, pixels[split:])):
            header = struct.pack('<IiiHHIIiiII', 40, self.width, -height, 1, 32, 0, len(colors), 0, 0, 0, 0)
            alpha = bytearray(len(colors))
            alpha[0::4] = alpha[1::4] = alpha[2::4] = colors[3::4]
            self.parts.append((height, header, colors, bytes(alpha)))

    def resize(self, width, head, body):
        height = head+body
        size = width*height*4
        header = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0, size, 0, 0, 0, 0)
        dc = create_dc(None)
        if not dc:
            return None
        buffer = ptr()
        bitmap = create_bitmap(dc, header, 0, c.byref(buffer), None, 0)
        if not bitmap:
            delete_dc(dc)
            return None
        previous = select(dc, bitmap)
        try:
            stretch_mode(dc, 4)
            brush_origin(dc, 0, 0, None)

            def scale_plane(index):
                for top, rows, part in zip((0, head), (head, body), self.parts):
                    source_height, source_header = part[:2]
                    stretch(dc, 0, top, width, rows, 0, 0, self.width, source_height,
                            part[index], source_header, 0, 0x00CC0020)
                return c.string_at(buffer, size)

            # HALFTONE smooths edges in RGB, so stretch alpha as a second grayscale plane.
            colors = bytearray(scale_plane(2))
            coverage = scale_plane(3)[0::4]
            colors[3::4] = coverage
            for index, opacity in enumerate(coverage):
                if opacity < 255:
                    pixel = index*4
                    for channel in range(pixel, pixel+3):
                        colors[channel] = min(colors[channel], opacity)
            return colors
        finally:
            select(dc, previous)
            delete(bitmap)
            delete_dc(dc)


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    header: bytes
    pixels: bytes

    @classmethod
    def open(cls, path):
        data = path.read_bytes()
        if path.suffix == '.zbm':
            data = zlib.decompress(data)
        if len(data) < 54 or data[:2] != b'BM':
            raise MediaError('The preview image is not a readable bitmap.')
        offset, = struct.unpack_from('<I', data, 10)
        width, height, planes, depth, compression = struct.unpack_from('<iiHHI', data, 18)
        if width <= 0 or height == 0 or planes != 1 or depth != 24 or compression != 0:
            raise MediaError('The preview image has an unsupported color format.')
        row_size = (width * 3 + 3) & ~3
        if offset < 54 or len(data) < offset + row_size * abs(height):
            raise MediaError('The preview image is incomplete.')
        return cls(width, abs(height), data[14:54], data[offset:])

    @classmethod
    def from_bgr(cls, width, height, pixels):
        if width % 4 or len(pixels) != width*height*3:
            raise MediaError('The scrub frame is incomplete.')
        header = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 24, 0, len(pixels), 0, 0, 0, 0)
        return cls(width, height, header, pixels)

    def viewport(self, width, height, left, top, scale):
        header = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        dc = create_dc(None)
        if not dc:
            raise MediaError('Windows could not create the preview surface.')
        buffer = ptr()
        bitmap = create_bitmap(dc, header, 0, c.byref(buffer), None, 0)
        if not bitmap:
            delete_dc(dc)
            raise MediaError('Windows could not allocate the preview bitmap.')
        previous = select(dc, bitmap)
        area = width * height
        try:
            c.memmove(buffer, b'\x17\x14\x13\x00' * area, area * 4)
            stretch_mode(dc, 3 if scale >= 1.8 else 4)
            brush_origin(dc, 0, 0, None)
            stretch(dc, round(left), round(top), max(1, round(self.width * scale)),
                    max(1, round(self.height * scale)), 0, 0, self.width, self.height,
                    self.pixels, self.header, 0, 0x00CC0020)
            bgrx = c.string_at(buffer, area * 4)
        finally:
            select(dc, previous)
            delete(bitmap)
            delete_dc(dc)
        rgb = bytearray(area * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = bgrx[2::4], bgrx[1::4], bgrx[0::4]
        return f'P6\n{width} {height}\n255\n'.encode() + rgb
