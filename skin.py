"""Antialiased shapes shared by the Windows controls."""

from collections import OrderedDict
from math import hypot
import struct
import tkinter as tk
import zlib


def photo(widget, width, height, radius, fill, border=''):
    root = widget._root()
    cache = getattr(root, '_shape_images', None)
    if cache is None:
        cache = root._shape_images = OrderedDict()
    key = width, height, radius, fill, border
    if key in cache:
        cache.move_to_end(key)
        return cache[key]

    radius = min(width/2, height/2, radius)
    rgb = bytes.fromhex(fill[1:])
    edge = bytes.fromhex(border[1:]) if border else None
    pixels = bytearray()
    for y in range(height):
        pixels.append(0)
        dy = abs(y+.5-height/2) - height/2 + radius
        for x in range(width):
            dx = abs(x+.5-width/2) - width/2 + radius
            offset = hypot(max(dx, 0), max(dy, 0)) + min(max(dx, dy), 0)
            opacity = min(1., max(0., radius+.5-offset))
            if edge is None or offset <= radius-1.5:
                color = rgb
            else:
                mix = min(1., max(0., offset-radius+1.5))
                color = bytes(round(a+(b-a)*mix) for a, b in zip(rgb, edge))
            pixels.extend(color + bytes([round(255*opacity)]))

    def chunk(name, data):
        payload = name + data
        return struct.pack('>I', len(data)) + payload + struct.pack('>I', zlib.crc32(payload))

    header = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')
    image = tk.PhotoImage(master=root, data=png, format='png')
    cache[key] = image
    if len(cache) > 160:
        cache.popitem(last=False)
    return image


def shape(canvas, x, y, width, height, radius, fill, border=''):
    image = photo(canvas, width, height, radius, fill, border)
    canvas.shape_images.append(image)
    canvas.create_image(x, y, anchor='nw', image=image)


class RateDrag:
    """Keep 20 pixels of reversible pointer travel at each crossed rate."""

    pause_width = 20.

    def __init__(self, value, x, pause_position=None):
        self.value, self.x = value, x
        self.pause_position = pause_position

    def move(self, x, units_per_pixel, stops, minimum, maximum):
        remaining, self.x = x-self.x, x
        while remaining and units_per_pixel:
            if self.pause_position is not None:
                depth = self.pause_position+remaining
                edge = min(self.pause_width, max(0., depth))
                if edge == depth:
                    self.pause_position = depth
                    break
                remaining = depth-edge
                self.pause_position = None

            forward = remaining > 0
            ordered = stops if forward else reversed(stops)
            stop = next((rate for rate in ordered if (rate > self.value if forward else rate < self.value)), None)
            if stop is not None:
                distance = (stop-self.value)/units_per_pixel
                if abs(remaining) >= abs(distance):
                    self.value = stop
                    remaining -= distance
                    self.pause_position = 0. if forward else self.pause_width
                    continue
            self.value = min(maximum, max(minimum, self.value+remaining*units_per_pixel))
            break
        return self.value
