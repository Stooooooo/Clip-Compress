"""Clip Compress, a compact Windows interface for local video encoding."""

from __future__ import annotations

import ctypes
from fractions import Fraction
from math import cos, sin, tau
from operator import add
import os
from pathlib import Path
from queue import Empty, Queue
from random import choice, uniform
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import webbrowser

from frames import Cutout, Frame, enable_preview_layer, paint_preview_layer
from media import (CODECS, COMMON_FRAME_RATES, DEFAULT_QUALITY, EXPORT_FRAME_RATES, LOW_RESOLUTIONS, RESOLUTIONS,
                   Cancelled, Engine, Job, PRESETS, fraction,
                   ScrubProxy, Settings, clock, dnd_directory, estimated_size, frame_rate_options, probe,
                   quality_parameters, ranked_size_choices, rate_label, reported_rate_label,
                   resolution_options, resolution_size, shape)
from preview_queue import PreviewQueue
from preferences import DEFAULTS, load_settings, save_settings
from skin import RateDrag, shape as paint_shape
from updates import (REPOSITORY, VERSION, UpdateError, clean_installed_update, discard_stage,
                     find_update, install_update, repository_slug, spawn_exe, stage_update)


BG, RAIL, PANEL, FIELD, VIEW = '#17181a', '#191a1d', '#202124', '#2b2d31', '#131417'
LINE, TEXT, MUTED, ACCENT, BLUE = '#3b3d43', '#eeeeef', '#a1a3aa', '#a9c5ed', '#3e83ed'
SOFT_BLUE, DISABLED, SUCCESS = '#303d52', '#7b7e86', '#a5cbb1'
MINT, VIOLET, GOLD = '#9dd7cc', '#c4b1f3', '#e3b584'
BLUE_SELECT = (SOFT_BLUE, '#547eb5', '#d2e3ff')
MINT_SELECT = ('#243f3d', '#567e76', '#b8e4da')
VIOLET_SELECT = ('#393147', '#776391', '#e0cef6')
FONT = 'Segoe UI'
CUSTOM_RATE_TEXT = 'Custom frame rate'
DONATE_URL = ''

DROP_PROMPTS = """\
Drop it here
Pull it, twist it, drop it!
Drop it like you mean it
Drop it, baby
Drop your load
Drag it, drop it
Drop it like it's hot
Drop it nice and slow
Please drop responsibly
Drop first, ask questions later
Insert loot here
Yeet your files here
Less talking, more dropping
Stop, drop, shut 'em down, open up shop
Unload right here
Drag it over, bad boy
Drop it and nobody gets hurt
Drop it for the plot
Drop it, mortal
Drop it to assert dominance
Drop me a lil' sum sum
Drop around and find out
Drop me maybe
One small drop for mankind
May the drop be with you
Another one bites the drop
Drop happens here
Literally just drop it here
Believe it or not, you can drop things here
Drop it. Don't overthink it.
Less hovering, more dropping
""".splitlines()


def label(parent, text='', size=12, color=TEXT, bold=False, **kwargs):
    return tk.Label(parent, text=text, font=(FONT, size, 'bold' if bold else 'normal'),
                    bg=parent.cget('bg'), fg=color, bd=0, **kwargs)


def round_rect(canvas, left, top, right, bottom, radius, **kwargs):
    radius = min(radius, (right-left)/2, (bottom-top)/2)
    return canvas.create_polygon(
        left+radius, top, right-radius, top, right, top, right, top+radius,
        right, bottom-radius, right, bottom, right-radius, bottom, left+radius, bottom,
        left, bottom, left, bottom-radius, left, top+radius, left, top,
        smooth=True, splinesteps=20, **kwargs,
    )


class Card(tk.Canvas):
    def __init__(self, parent, padding=16, color=PANEL):
        super().__init__(parent, bg=parent.cget('bg'), bd=0, highlightthickness=0, height=2, width=2)
        self.padding, self.color = padding, color
        self.content = tk.Frame(self, bg=color)
        self.slot = self.create_window(padding, padding, window=self.content, anchor='nw')
        self.bind('<Configure>', self.resize)
        self.content.bind('<Configure>', self.resize)

    def resize(self, _event=None):
        width, height = self.winfo_width(), self.winfo_height()
        requested = self.content.winfo_reqheight() + self.padding * 2
        if int(self.cget('height')) != requested:
            self.configure(height=requested)
        if width <= 2 or height <= 2:
            return
        self.itemconfigure(self.slot, width=max(1, width - 2 * self.padding))
        self.delete('background')
        round_rect(self, 0, 0, width-1, height-1, 15, fill=self.color, outline='', tags='background')
        self.tag_lower('background')


class Options(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=RAIL)
        self.canvas = tk.Canvas(self, bg=RAIL, highlightthickness=0, bd=0, yscrollincrement=24)
        self.canvas.pack(fill='both', expand=True)
        self.content = tk.Frame(self.canvas, bg=RAIL)
        self.slot = self.canvas.create_window(0, 0, window=self.content, anchor='nw')
        self.canvas.bind('<Configure>', self.reflow)
        self.content.bind('<Configure>', self.reflow)
        root = self.winfo_toplevel()
        root.bind('<MouseWheel>', self.wheel, add=True)
        root.bind('<FocusIn>', self.see, add=True)

    def reflow(self, _event=None):
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        requested = self.content.winfo_reqheight()
        self.canvas.itemconfigure(self.slot, width=width)
        self.canvas.configure(scrollregion=(0, 0, width, max(requested, height)))
        if requested <= height:
            self.canvas.yview_moveto(0.)

    def is_inside(self, widget):
        return widget in (self.canvas, self.content) or str(widget).startswith(str(self.content)+'.')

    def wheel(self, event):
        if self.is_inside(event.widget) and self.content.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-2 if event.delta > 0 else 2, 'units')

    def see(self, event):
        height = self.canvas.winfo_height()
        requested = self.content.winfo_reqheight()
        if requested <= height or not self.is_inside(event.widget):
            return
        top = event.widget.winfo_rooty() - self.canvas.winfo_rooty()
        bottom = top + event.widget.winfo_height()
        if top < 0 or bottom > height:
            offset = top if top < 0 else bottom-height
            self.canvas.yview_moveto((self.canvas.canvasy(0)+offset)/requested)


class Tip:
    def __init__(self, widget, text, *, targets=None):
        self.widget = widget
        self.texts = {widget: text, **(targets or {})}
        self.window, self.caption = None, None
        tips = widget._root().tips
        tips.add(self)
        for target in self.texts:
            for event in ('<Enter>', '<Motion>', '<B1-Motion>'):
                target.bind(event, self.move, add=True)
            target.bind('<Leave>', self.leave, add=True)
        widget.bind('<Unmap>', self.hide, add=True)
        widget.bind('<Destroy>', lambda event: (self.hide(), tips.discard(self)), add=True)

    def move(self, event):
        if not self.widget._root().tooltips_enabled:
            return
        value = self.texts[event.widget]
        text = value() if callable(value) else value
        if not text:
            self.hide()
            return
        if self.window is None:
            tip = self.window = tk.Toplevel(self.widget)
            tip.withdraw()
            tip.overrideredirect(True)
            tip.attributes('-topmost', True)
            tip.configure(bg='#626471')
            ins = tk.Frame(tip, bg='#292c33', padx=11, pady=8)
            ins.pack(padx=1, pady=1)
            self.caption = label(ins, '', 11, wraplength=335, justify='left')
            self.caption.pack()
        tip = self.window
        if self.caption.cget('text') != text:
            self.caption.configure(text=text)
            tip.update_idletasks()
            if self.window is not tip:
                return
        width, height = tip.winfo_reqwidth(), tip.winfo_reqheight()
        x, y = event.x_root + 17, event.y_root + 20
        if x + width > tip.winfo_screenwidth() - 6:
            x = event.x_root - width - 16
        if y + height > tip.winfo_screenheight() - 28:
            y = event.y_root - height - 14
        tip.geometry(f'{x:+d}{y:+d}')
        if tip.state() == 'withdrawn':
            tip.deiconify()

    def leave(self, event):
        if len(self.texts) > 1:
            x = event.x_root - self.widget.winfo_rootx()
            y = event.y_root - self.widget.winfo_rooty()
            if 0 <= x < self.widget.winfo_width() and 0 <= y < self.widget.winfo_height():
                return
        self.hide()

    def hide(self, _event=None):
        tip, self.window = self.window, None
        if tip is not None:
            tip.destroy()


class Button(tk.Canvas):
    def __init__(self, parent, text, command, *, primary=False, width=94, tip=None, height=39,
                 colors=BLUE_SELECT, text_size=11, leading=None):
        super().__init__(parent, bg=parent.cget('bg'), width=width, height=height,
                         takefocus=True, bd=0, highlightthickness=0, cursor='hand2')
        self.text, self.command, self.primary = text, command, primary
        self.colors, self.text_size = colors, text_size
        self.leading = leading
        self.subtitle = ''
        self.enabled, self.active, self.hover = True, False, False
        self.pressed = False
        self.bind('<Configure>', self.draw)
        self.bind('<FocusIn>', self.draw)
        self.bind('<FocusOut>', self.draw)
        self.bind('<Enter>', lambda _: self.set_hover(True))
        self.bind('<Leave>', lambda _: self.set_hover(False))
        self.bind('<Button-1>', self.press)
        self.bind('<ButtonRelease-1>', self.invoke)
        self.bind('<space>', self.invoke)
        self.bind('<Return>', self.invoke)
        if tip:
            Tip(self, tip)

    def set_hover(self, hover):
        self.hover = hover
        if not hover:
            self.pressed = False
        self.draw()

    def press(self, _event):
        if self.enabled:
            self.focus_set()
            self.pressed = True
            self.draw()
        return 'break'

    def update_state(self, *, enabled=None, active=None, text=None, subtitle=None):
        if enabled is not None:
            self.enabled = enabled
            self.configure(takefocus=enabled, cursor='hand2' if enabled else 'arrow')
        if active is not None:
            self.active = active
        if text is not None:
            self.text = text
        if subtitle is not None:
            self.subtitle = subtitle
        self.draw()

    def invoke(self, event=None):
        if event is not None and event.type == tk.EventType.ButtonRelease and not self.pressed:
            return 'break'
        self.pressed = False
        self.draw()
        if self.enabled:
            self.command()
        return 'break'

    def draw(self, _event=None):
        self.delete('all')
        w, h = self.winfo_width(), self.winfo_height()
        if w < 7 or h < 7:
            return
        fill, outline, color = FIELD, LINE, TEXT
        if not self.enabled:
            fill, outline, color = '#25262a', '#303136', DISABLED
        elif self.primary:
            fill, outline, color = ('#96bfff' if self.hover else '#86b4fd'), '#9ec5ff', '#132135'
        elif self.active:
            fill, outline, color = self.colors
        elif self.hover:
            fill = '#373a40'
        if self.enabled and self.focus_get() is self:
            outline = ACCENT
        self.shape_images = []
        paint_shape(self, 1, 1, w-2, h-2, 3, fill, outline)
        y = h/2 - (8 if self.subtitle else 0)
        font = (FONT, self.text_size, 'bold' if self.primary else 'normal')
        caption = self.create_text(w/2, y, text=self.text, fill=color, font=font)
        if self.leading:
            glyph, glyph_color = self.leading
            width = self.bbox(caption)[2]-self.bbox(caption)[0]
            symbol = self.create_text(0, y, text=glyph, fill=glyph_color, font=font)
            span = self.bbox(symbol)[2]-self.bbox(symbol)[0]
            self.move(caption, (span+5)/2, 0)
            self.move(symbol, w/2-(width+5)/2, 0)
        if self.subtitle:
            self.create_text(w/2, h/2+9, text=self.subtitle, fill=MINT, font=(FONT, 8, 'bold'))


class ExportAnimation:
    def __init__(self, comparison, assets):
        self.parent = comparison
        self.background = bytes.fromhex(comparison.cget('bg')[1:])[::-1]
        path = assets / 'keanu.spr'
        self.source = Cutout(path) if path.is_file() else None
        self.layer = None
        self.fade_timer = self.finish_timer = self.resize_timer = None
        comparison.bind('<Configure>', self.resize, add='+')

    def show(self):
        self.hide()
        self.layer = tk.Frame(self.parent, bd=0, highlightthickness=0, takefocus=False)
        enable_preview_layer(self.layer.winfo_id())
        self.size = None
        self.sprite = None
        self.sprite_size = None
        self.frame_index = 0
        self.shade = 0
        started = monotonic()

        def fade():
            amount = min(1., (monotonic()-started)/.18)
            self.shade = round(204*amount*(2-amount))
            self.paint()
            self.fade_timer = self.parent.after(16, fade) if amount < 1 else None

        fade()

    def seek(self, fraction):
        if self.layer is None or self.source is None:
            return
        index = max(self.frame_index, int(fraction*50))
        if index != self.frame_index:
            self.frame_index = index
            self.paint()

    def resize(self, _event):
        if self.layer is not None and self.resize_timer is None:
            self.resize_timer = self.parent.after_idle(self.paint_resize)

    def paint_resize(self):
        self.resize_timer = None
        self.paint()

    def paint(self):
        width, height = self.parent.winfo_width(), self.parent.winfo_height()
        if (width, height) != self.size:
            self.size = width, height
            self.layer.place(x=0, y=0, width=width, height=height)
            self.layer.lift()
        backdrop = tuple((channel*self.shade+127)//255 for channel in self.background)
        pixels = bytearray(bytes((*backdrop, self.shade))*(width*height))
        if self.source and min(width, height) > 16:
            self.paint_sprite(pixels, width, height, backdrop)
        paint_preview_layer(self.layer.winfo_id(), width, height, pixels)

    def paint_sprite(self, pixels, width, height, backdrop):
        source = self.source
        body = source.height-source.collar
        tall_scale = 2.5567  # The fitted vertical scale below the collar in the full-height pose.
        scale = min((width-12)/source.width, (height-12)/(source.collar+body*tall_scale))
        start_scale = tall_scale+(1-tall_scale)*.2
        end_scale = (.8*source.height-source.collar)/body
        body_scale = start_scale+(end_scale-start_scale)*self.frame_index/50
        sprite_width = max(1, round(source.width*scale))
        head_height, body_height = max(1, round(source.collar*scale)), max(1, round(body*scale*body_scale))
        size = sprite_width, head_height, body_height
        if self.sprite_size != size:
            self.sprite = source.resize(*size)
            self.sprite_size = size
        if self.sprite is None:
            return
        sprite_height = head_height+body_height
        x, y = (width-sprite_width)//2, (height-sprite_height)//2
        # Composite the cutout over the background-color wash, leaving its opaque pixels intact.
        sprite = self.sprite.copy()
        coverage = sprite[3::4]
        for index, color in enumerate(backdrop):
            contribution = bytes(((255-a)*color+127)//255 for a in range(256))
            sprite[index::4] = bytes(map(add, sprite[index::4], coverage.translate(contribution)))
        alpha = bytes(a+((255-a)*self.shade+127)//255 for a in range(256))
        sprite[3::4] = coverage.translate(alpha)
        stride = sprite_width*4
        for line in range(sprite_height):
            row = sprite[line*stride:(line+1)*stride]
            dest = ((y+line)*width+x)*4
            pixels[dest:dest+len(row)] = row

    def complete(self):
        if self.layer is not None:
            self.seek(1.)
            self.finish_timer = self.parent.after(500, self.hide)

    def hide(self):
        if self.layer is None:
            return
        for timer in (self.fade_timer, self.finish_timer, self.resize_timer):
            if timer is not None:
                self.parent.after_cancel(timer)
        self.fade_timer = self.finish_timer = self.resize_timer = None
        self.layer.destroy()
        self.layer = None


class ModeToggle(tk.Canvas):
    def __init__(self, parent, change):
        super().__init__(parent, bg=parent.cget('bg'), width=84, height=31, bd=0,
                         highlightthickness=0, takefocus=True, cursor='hand2')
        self.change = change
        self.mode = 'ez'
        self.enabled = True
        for event in ('<Configure>', '<FocusIn>', '<FocusOut>'):
            self.bind(event, self.draw)
        self.bind('<Button-1>', self.click)
        self.bind('<Left>', lambda _: self.select('ez'))
        self.bind('<Right>', lambda _: self.select('pro'))
        for key in ('<space>', '<Return>'):
            self.bind(key, lambda _: self.select('pro' if self.mode == 'ez' else 'ez'))
        Tip(self, 'Switch between simple size controls and advanced settings.')

    def click(self, event):
        self.focus_set()
        return self.select('ez' if event.x < self.winfo_width()/2 else 'pro')

    def select(self, mode):
        if self.enabled and mode != self.mode:
            self.change(mode)
        return 'break'

    def update_state(self, mode, enabled):
        self.mode, self.enabled = mode, enabled
        self.configure(takefocus=enabled, cursor='hand2' if enabled else 'arrow')
        self.draw()

    def draw(self, _event=None):
        self.delete('all')
        width, height = self.winfo_width(), self.winfo_height()
        if min(width, height) < 10:
            return
        self.shape_images = []
        edge = '#5c6e86' if self.focus_get() is self else LINE
        paint_shape(self, 1, 1, width-2, height-2, height/2, VIEW, edge)
        for index, name in enumerate(('ez', 'pro')):
            start = index*width/2
            active = self.mode == name
            color = MUTED
            if active:
                background = GOLD if name == 'pro' else SOFT_BLUE
                if self.enabled:
                    color = '#2c1f12' if name == 'pro' else BLUE_SELECT[2]
                paint_shape(self, int(start)+4, 4, width//2-8, height-8, (height-8)/2,
                            background if self.enabled else FIELD)
            # Align the lowercase bodies to a shared baseline in both states.
            rise = round(self.winfo_fpixels('2p'))
            nudge = -2 if name == 'ez' else 0
            self.create_text(start+width/4+nudge, height/2-rise, text=name,
                             font=('Segoe UI Semibold', 11), fill=color)


class SettingSwitch(tk.Canvas):
    def __init__(self, parent, activate):
        super().__init__(parent, bg=parent.cget('bg'), width=44, height=26, bd=0,
                         highlightthickness=0, takefocus=True, cursor='hand2')
        self.active = False
        for event in ('<Configure>', '<FocusIn>', '<FocusOut>'):
            self.bind(event, self.draw)
        self.bind('<Button-1>', lambda _: self.focus_set())
        for event in ('<ButtonRelease-1>', '<space>', '<Return>'):
            self.bind(event, lambda _: activate())

    def update_state(self, active):
        self.active = active
        self.draw()

    def draw(self, _event=None):
        self.delete('all')
        self.shape_images = []
        border = '#738095' if self.focus_get() is self else LINE
        paint_shape(self, 1, 2, 42, 22, 11, SOFT_BLUE if self.active else FIELD, border)
        paint_shape(self, 24 if self.active else 6, 6, 14, 14, 7, ACCENT if self.active else MUTED)


STEP_PALETTE = (MINT, '#9ccfe5', '#92bdf0', '#9dacf1', '#b4a1ed', '#caa6d8', GOLD)
STEP_INSET = 12


def draw_step_scale(canvas, stops, selected, enabled, *, show_dots=True, locations=None):
    width, height = canvas.winfo_width(), canvas.winfo_height()
    if width <= 2*STEP_INSET or height < 14:
        return
    center = height/2
    spacing = (width-2*STEP_INSET)/stops
    if locations is None:
        locations = [STEP_INSET+index*spacing for index in range(stops+1)]
    radius = max(1, min(3, int(spacing/4)))
    gap = min(7, max(radius+1, spacing*.33)) if show_dots else min(2, spacing/4)
    colors = [STEP_PALETTE[round(index*(len(STEP_PALETTE)-1)/stops)] for index in range(stops+1)]
    if spacing > 2*gap:
        for index in range(stops):
            x, next_x = locations[index:index+2]
            left = x if not show_dots and index == 0 else x+gap
            right = next_x if not show_dots and index == stops-1 else next_x-gap
            canvas.create_line(left, center, right, center, width=3,
                               fill=colors[index] if enabled else LINE)
    y = round(center)
    if show_dots:
        for position, color in zip(locations, colors):
            x = round(position)
            paint_shape(canvas, x-radius, y-radius, 2*radius, 2*radius, radius, color if enabled else FIELD)
    x = round(locations[selected])
    clearance = max(8, min(10, int(spacing)-radius))
    paint_shape(canvas, x-clearance, y-clearance, 2*clearance, 2*clearance, clearance, canvas.cget('bg'))
    paint_shape(canvas, x-7, y-7, 14, 14, 7, colors[selected] if enabled else FIELD)


class TargetSizeScale(tk.Canvas):
    def __init__(self, parent, position, *, segmented=True, height=27):
        super().__init__(parent, bg=parent.cget('bg'), height=height, width=237, bd=0, highlightthickness=0)
        self.position = position
        self.segmented = segmented
        self.inset = STEP_INSET if segmented else 7
        self.maximum = 1
        self.enabled = False
        for event in ('<Configure>', '<FocusIn>', '<FocusOut>'):
            self.bind(event, self.draw)
        position.trace_add('write', self.draw)

    def update_state(self, maximum, enabled):
        self.maximum, self.enabled = maximum, enabled
        self.configure(takefocus=enabled, cursor='hand2' if enabled else 'arrow')
        self.draw()

    def track_fraction(self, x):
        span = max(1, self.winfo_width()-2*self.inset)
        return min(1., max(0., (x-self.inset)/span))

    def draw(self, *_):
        self.delete('all')
        self.shape_images = []
        if self.segmented:
            index = min(self.maximum, max(0, round(self.position.get())))
            draw_step_scale(self, self.maximum, index, self.enabled, show_dots=False)
            return
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 14 or height <= 8:
            return
        center = height/2
        step = (width-14)/self.maximum
        track = '#63666f' if self.enabled else FIELD
        paint_shape(self, 7, int(center)-2, width-14, 4, 2, track)
        x = 7 + step*self.position.get()
        paint_shape(self, round(x)-6, round(center)-6, 12, 12, 3, VIOLET if self.enabled else DISABLED)


class ContinuousScale(tk.Canvas):
    def __init__(self, parent, position):
        super().__init__(parent, bg=parent.cget('bg'), height=20, width=237, bd=0, highlightthickness=0)
        self.position = position
        self.minimum, self.maximum = 0., 1.
        self.stops = ()
        self.enabled = False
        self.bind('<Configure>', self.draw)
        position.trace_add('write', self.draw)

    def limits(self, minimum, maximum, stops=()):
        self.minimum, self.maximum = minimum, maximum
        self.stops = stops
        self.draw()

    def update_state(self, enabled, *, dragging=False):
        self.enabled = enabled
        cursor = 'none' if dragging and enabled else 'hand2' if enabled else 'arrow'
        self.configure(takefocus=enabled, cursor=cursor)
        self.draw()

    def draw(self, *_):
        self.delete('all')
        self.shape_images = []
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 14 or height <= 8:
            return
        y = height//2
        track = '#555866' if self.enabled else FIELD
        span = self.maximum-self.minimum or 1
        end = width-7
        marks = sorted({round(7+(width-14)*(stop-self.minimum)/span) for stop in self.stops})
        start = 7
        for previous, mark, following in zip((7, *marks), marks, (*marks[1:], end)):
            gap = min(2, max(1, min(mark-previous, following-mark)//3))
            if mark-gap > start:
                paint_shape(self, start, y-2, mark-gap-start, 4, 2, track)
            start = mark+gap
        if end > start:
            paint_shape(self, start, y-2, end-start, 4, 2, track)
        progress = min(1., max(0., (self.position.get()-self.minimum)/span))
        x = round(7+(width-14)*progress)
        paint_shape(self, x-6, y-6, 12, 12, 3, VIOLET if self.enabled else DISABLED)


class QualityScale(tk.Canvas):
    def __init__(self, parent, changed):
        super().__init__(parent, bg=parent.cget('bg'), height=27, width=237, bd=0,
                         highlightthickness=0, takefocus=True, cursor='hand2')
        self.changed, self.index, self.hover, self.enabled = changed, DEFAULT_QUALITY, DEFAULT_QUALITY, True
        self.bind('<Configure>', self.draw)
        self.bind('<FocusIn>', self.draw)
        self.bind('<FocusOut>', self.draw)
        self.bind('<Enter>', self.pointer)
        self.bind('<Motion>', self.pointer)
        self.bind('<Button-1>', self.choose)
        self.bind('<B1-Motion>', self.choose)
        self.bind('<Left>', lambda _: self.step(-1))
        self.bind('<Right>', lambda _: self.step(1))
        Tip(self, lambda: f'{PRESETS[self.hover].label}\n{PRESETS[self.hover].tip}')

    def location(self, index):
        width = max(30, self.winfo_width())
        last = len(PRESETS)-1
        half_span = width//2-STEP_INSET
        # Round the endpoints and stops symmetrically around the Balanced pixel.
        return (width+1)//2 + round(half_span*(2*index-last)/last)

    def pointer(self, event):
        self.hover = min(range(len(PRESETS)), key=lambda index: abs(self.location(index)-event.x))

    def choose(self, event):
        if self.enabled:
            self.focus_set()
            self.pointer(event)
            self.step(self.hover-self.index)

    def step(self, delta):
        if self.enabled:
            index = max(0, min(len(PRESETS)-1, self.index+delta))
            self.changed(index)
        return 'break'

    def update_state(self, index, enabled):
        self.index, self.enabled = index, enabled
        self.configure(takefocus=enabled, cursor='hand2' if enabled else 'arrow')
        self.draw()

    def draw(self, _event=None):
        self.delete('all')
        self.shape_images = []
        locations = [self.location(index) for index in range(len(PRESETS))]
        draw_step_scale(self, len(PRESETS)-1, self.index, self.enabled, locations=locations)


class Comparison:
    def __init__(self, parent, on_zoom):
        self.images = [None, None]
        self.photos = [None, None]
        self.empty = ['Open a video to view a frame', 'No compressed preview']
        self.holders = []
        self.views = []
        self.captions = []
        self.zoom = 1.
        self.center = [.5, .5]
        self.anchor = None
        self.after = None
        self.parent, self.on_zoom = parent, on_zoom
        parent.columnconfigure((0, 1), weight=1, uniform='compare')
        parent.rowconfigure(0, weight=1)
        for i in range(2):
            frame = tk.Frame(parent, bg=BG)
            frame.grid(row=0, column=i, sticky='nsew', padx=(0, 6) if i == 0 else (6, 0))
            holder = tk.Frame(frame, bg=BG)
            holder.pack(fill='both', expand=True)
            self.holders.append(holder)
            caption = label(holder, ('Original', 'Compressed')[i], 12, (MINT,VIOLET)[i], True)
            caption.place(x=0, y=0, anchor='nw')
            self.captions.append(caption)
            canvas = tk.Canvas(holder, bg=VIEW, highlightthickness=1, highlightbackground=LINE, bd=0)
            canvas.place(x=0, y=26, anchor='nw', width=16, height=9)
            holder.bind('<Configure>', self.size_views)
            self.views.append(canvas)
            canvas.bind('<Configure>', lambda _: self.redraw())
            canvas.bind('<MouseWheel>', lambda e: self.change_zoom(1.20 if e.delta > 0 else 1/1.20,
                                                                   e.widget, e.x, e.y))
            canvas.bind('<ButtonPress-1>', lambda e: self.start_pan(e))
            canvas.bind('<B1-Motion>', lambda e: self.pan(e))
            canvas.bind('<ButtonRelease-1>', lambda _: self.end_pan())
            canvas.bind('<Double-Button-1>', lambda _: self.fit())

    def size_views(self, _event):
        available_width = min(holder.winfo_width() for holder in self.holders)
        available_height = min(holder.winfo_height() for holder in self.holders)
        ratio_unit = max(1, min(available_width//4, (available_height-26)//3))
        width, height = ratio_unit*4, ratio_unit*3
        top = max(26, (available_height-height+26)//2)
        for holder, view, caption in zip(self.holders, self.views, self.captions):
            left = (holder.winfo_width()-width)//2
            view.place_configure(x=left, y=top, width=width, height=height)
            caption.place_configure(x=left, y=top-26)

    def load(self, index, image):
        self.images[index] = image
        self.redraw()

    def placeholder(self, index, message):
        self.images[index] = None
        self.empty[index] = message
        self.redraw()

    def fit(self):
        self.zoom = 1.
        self.center = [.5, .5]
        self.on_zoom(self.zoom)
        self.redraw()

    def span(self, view, image):
        w, h = image.width, image.height
        scale = min(view.winfo_width()/w, view.winfo_height()/h) * self.zoom
        return w*scale, h*scale, scale

    def change_zoom(self, multiplier, view=None, x=None, y=None):
        if self.images[0] is None:
            return
        previous = self.zoom
        self.zoom = max(1., min(12., self.zoom * multiplier))
        if self.zoom == 1:
            self.center = [.5, .5]
        elif view is not None:
            index = self.views.index(view)
            image = self.images[index]
            if image is not None:
                w, h, _ = self.span(view, image)
                self.center[0] += (x - view.winfo_width()/2) * (self.zoom/previous-1) / w
                self.center[1] += (y - view.winfo_height()/2) * (self.zoom/previous-1) / h
        self.on_zoom(self.zoom)
        self.redraw()

    def start_pan(self, event):
        index = self.views.index(event.widget)
        if self.images[index] is not None and self.zoom > 1:
            self.anchor = (index, event.x, event.y)
            event.widget.configure(cursor='hand2')

    def end_pan(self):
        self.anchor = None
        self.redraw()

    def pan(self, event):
        if self.anchor is None:
            return
        index, x, y = self.anchor
        w, h, _ = self.span(self.views[index], self.images[index])
        self.center[0] -= (event.x - x)/w
        self.center[1] -= (event.y - y)/h
        self.center = [max(0, min(1, axis)) for axis in self.center]
        self.anchor = (index, event.x, event.y)
        self.redraw()

    def redraw(self):
        if self.after is None:
            self.after = self.parent.after_idle(self.render)

    def render(self):
        self.after = None
        for index, view in enumerate(self.views):
            width, height = view.winfo_width(), view.winfo_height()
            if width < 4 or height < 4:
                continue
            view.delete('all')
            image = self.images[index]
            if image is None:
                self.photos[index] = None
                view.create_text(width/2, height/2, text=self.empty[index], fill=MUTED,
                                 font=(FONT, 12), width=width-24, justify='center')
                continue
            view.configure(cursor='fleur' if self.zoom > 1 else 'arrow')
            w, h, scale = self.span(view, image)
            left = width/2 - self.center[0]*w
            top = height/2 - self.center[1]*h
            photo = self.photos[index] = tk.PhotoImage(data=image.viewport(width, height, left, top, scale), format='PPM')
            view.create_image(0, 0, anchor='nw', image=photo)


def size_text(value):
    if value is None:
        return 'Size unknown'
    if isinstance(value, tuple):
        low, high = value
        return f'{low:.0f}–{high:.0f} MB' if high >= 10 else f'{low:.1f}–{high:.1f} MB'
    return f'~{value:.0f} MB' if value >= 10 else f'~{value:.1f} MB'


class App:
    def __init__(self, root):
        self.root = root
        saved = load_settings()
        self.preferences = {key: saved[key] if type(saved.get(key)) is bool else default
                            for key, default in DEFAULTS.items()}
        self.update_repository = repository_slug(REPOSITORY or saved.get('update_repository'))
        self.available_update = None
        self.checking_update = False
        self.update_cancel = None
        root.tooltips_enabled = self.preferences['tooltips']
        root.tips = set()
        self.in_settings = False
        root.title('Clip Compress')
        root.configure(bg=BG)
        height = min(795, root.winfo_screenheight()-90)
        width = min(1370, root.winfo_screenwidth()-70)
        root.minsize(min(990,width), min(760,height))
        root.geometry(f'{width}x{height}')
        self.assets = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
        icon = self.assets / 'app-stooo.ico'
        if not icon.is_file():
            icon = self.assets / 'app.ico'
        if icon.is_file():
            root.iconbitmap(default=str(icon))
        self.engine, self.events = Engine(), Queue()
        self.job = None
        self.done = None
        self.kind = ''
        self.closing = False
        self.session = TemporaryDirectory(prefix='clip-compress-')
        self.pool = PreviewQueue(self.session.name, self.engine, self.events)
        self.file = self.folder = None
        self.timestamp = 0.
        self.rates = {}
        self.rate_key = None
        self.last_rate = fraction(saved.get('rate'))
        self.codec, self.quality, self.resolution = 'H.264', DEFAULT_QUALITY, 1080
        codec, quality, resolution = saved.get('codec'), saved.get('quality'), saved.get('resolution', 1080)
        if isinstance(codec, str) and codec in CODECS:
            self.codec = codec
        if type(quality) is int and 0 <= quality < len(PRESETS):
            self.quality = quality
        if resolution is None or (type(resolution) is int and resolution in (RESOLUTIONS | LOW_RESOLUTIONS)):
            self.resolution = resolution
        self.resolutions = {}
        self.mode = 'pro' if saved.get('mode') == 'pro' else 'ez'
        self.pro_size_choices = []
        self.ez_size_choices = {}
        self.size_choices = []
        self.size_indices = {}
        self.size_dragging = False
        self.original_rate = None
        self.original_resolution = None
        self.previews = {}
        self.preview_key = None
        self.preview_timer = None
        self.preview_pending = False
        self.performance = 1 if saved.get('preview_speed') == 1 else 2
        self.proxy = None
        self.proxy_task = None
        self.proxy_complete = False
        self.proxy_frame = None
        self.original_task = None
        self.original_at = None
        self.original_timer = None
        self.original_pending = False
        self.next_action = None
        self.busy_frames = ()
        self.busy_index = 0
        self.build()
        self.render_animation = ExportAnimation(self.comparison, self.assets)
        self.register_drop()
        self.refresh()
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Control-o>', lambda _: self.open_file())
        root.bind('<Escape>', lambda _: self.open_settings() if self.in_settings else self.cancel())
        self.poll_timer = root.after(70, self.poll)
        if sys.platform == 'win32':
            root.after_idle(self.dark_window)

    def build(self):
        root = self.root
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('Clip.Horizontal.TProgressbar', background='#86b4fd', troughcolor=FIELD,
                        bordercolor=FIELD, darkcolor='#86b4fd', lightcolor='#86b4fd', thickness=5)
        workspace = tk.Frame(root, bg=BG)
        workspace.pack(fill='both', expand=True, padx=25, pady=(18, 14))
        header = tk.Frame(workspace, bg=BG)
        header.pack(fill='x', pady=(0, 14))
        brand = tk.Frame(header, bg=BG)
        brand.pack(side='left')
        label(brand, 'Clip Compress', 27, bold=True).pack(side='left')
        label(brand, 'by Stooo', 8, '#505258').pack(side='left', anchor='s', padx=(6, 0), pady=(0, 7))
        self.open_button = Button(header, 'Open video…', self.open_file, width=136, tip='Open a video from disk. Ctrl+O')
        self.open_button.pack(side='right')
        self.settings_button = Button(header, 'Settings', self.open_settings, width=108)
        self.settings_button.pack(side='right', padx=(0, 8))
        self.main_page = tk.Frame(workspace, bg=BG)
        self.main_page.pack(fill='both', expand=True)
        self.build_settings_page(workspace)

        source = Card(self.main_page, 13)
        source.pack(fill='x', pady=(0, 14))
        self.drop_target = source.content
        self.file_name = label(source.content, 'No video loaded', 15, bold=True, anchor='w')
        self.file_name.pack(fill='x', padx=4)
        self.file_info = label(source.content, '', 12, MINT, anchor='w')
        self.file_info.pack(fill='x', padx=4, pady=(3, 0))
        Tip(self.file_name, lambda: str(self.file.path) if self.file else '')

        dock = Card(self.main_page, 13)
        dock.pack(side='bottom', fill='x')
        footer = tk.Frame(self.main_page, bg=BG, height=32)
        footer.pack(side='bottom', fill='x', pady=(7, 7))
        self.status = label(footer, 'Ready', 11, MUTED, anchor='w')
        self.status.place(x=0, rely=.5, relwidth=1, width=-410, anchor='w')
        self.progress = ttk.Progressbar(footer, style='Clip.Horizontal.TProgressbar', maximum=100, length=135)
        self.cache_label = label(footer, '', 10, VIOLET, anchor='e')
        self.cache_label.place(relx=1, x=0, rely=.5, width=150, anchor='e')
        self.speed_controls = speeds = tk.Frame(footer, bg=BG)
        label(speeds, 'Preview speed', 10, MUTED).pack(side='left', padx=(0, 7))
        self.speed_buttons = {}
        for name, count, tip in (
            ('Slow', 1, 'One background encode at a time. Lowest system load.'),
            ('Fast', 2, 'Up to two concurrent NVIDIA encodes. CPU encoding stays single-job.'),
        ):
            button = Button(speeds, name, lambda value=count: self.set_speed(value), width=76,
                            height=28, tip=tip, colors=VIOLET_SELECT)
            button.pack(side='left', padx=(0, 3))
            self.speed_buttons[count] = button

        body = tk.Frame(self.main_page, bg=BG)
        body.pack(fill='both', expand=True)
        rail = tk.Frame(body, bg=RAIL, width=331, highlightbackground='#34373d', highlightthickness=1)
        rail.pack(side='left', fill='y', padx=(0, 19))
        rail.pack_propagate(False)
        rail_header = tk.Frame(rail, bg=RAIL)
        rail_header.pack(fill='x', padx=14, pady=(13, 2))
        label(rail_header, 'Export settings', 15, bold=True).pack(side='left')
        self.mode_toggle = ModeToggle(rail_header, self.set_mode)
        self.mode_toggle.pack(side='right')
        self.pro_estimate = estimate = tk.Frame(rail, bg='#202831', padx=11, pady=6)
        estimate_header = tk.Frame(estimate, bg=estimate.cget('bg'))
        estimate_header.pack(fill='x')
        label(estimate_header, 'Expected output', 12, ACCENT, True, anchor='w').pack(side='left')
        pro_readout = label(estimate_header, '', 11, VIOLET, True)
        pro_readout.pack(side='right')
        size_row = tk.Frame(estimate, bg=estimate.cget('bg'))
        size_row.pack(fill='x', pady=(2, 0))
        label(size_row, 'Larger', 10, MUTED).pack(side='left')
        label(size_row, 'Smaller', 10, MUTED).pack(side='right')
        pro_position = tk.DoubleVar(value=0.)
        pro_slider = TargetSizeScale(size_row, pro_position, segmented=False, height=21)
        pro_slider.pack(fill='x', expand=True, padx=7)
        self.output_info = label(estimate, 'Open a video for an estimate', 11, TEXT,
                                 justify='left', height=2, anchor='w')
        self.output_info.pack(fill='x', pady=(2, 0))
        Tip(estimate, self.estimate_tip, targets={
            self.output_info: self.estimate_tip,
            estimate_header: self.estimate_tip,
            **dict.fromkeys(estimate_header.winfo_children(), self.estimate_tip),
            **dict.fromkeys((size_row, *size_row.winfo_children()), self.size_tip),
        })
        self.options = Options(rail)
        self.options.pack(fill='both', expand=True, padx=14)

        self.target_controls = tk.Frame(self.options.content, bg=RAIL)
        target_header = tk.Frame(self.target_controls, bg=RAIL)
        target_header.pack(fill='x', pady=(10, 0))
        label(target_header, 'Target size', 12, MUTED, True).pack(side='left')
        ez_readout = label(target_header, '', 12, VIOLET, True)
        ez_readout.pack(side='right')
        ez_position = tk.DoubleVar(value=0.)
        ez_slider = TargetSizeScale(self.target_controls, ez_position)
        ez_slider.pack(fill='x', pady=(2, 0))
        target_limits = tk.Frame(self.target_controls, bg=RAIL)
        target_limits.pack(fill='x')
        label(target_limits, 'Larger', 10, MUTED).pack(side='left')
        label(target_limits, 'Smaller', 10, MUTED).pack(side='right')
        Tip(self.target_controls, self.size_tip, targets=dict.fromkeys(
            (target_header, *target_header.winfo_children(), ez_slider, target_limits, *target_limits.winfo_children()),
            self.size_tip))
        self.size_controls = {
            'ez': (ez_slider, ez_position, ez_readout),
            'pro': (pro_slider, pro_position, pro_readout),
        }
        for slider, _, _ in self.size_controls.values():
            slider.bind('<Button-1>', self.drag_size)
            slider.bind('<B1-Motion>', self.drag_size, add=True)
            slider.bind('<ButtonRelease-1>', self.release_size)
            slider.bind('<Left>', lambda _: self.step_size(-1))
            slider.bind('<Right>', lambda _: self.step_size(1))
            slider.bind('<Home>', lambda _: self.step_size(-len(self.size_choices)))
            slider.bind('<End>', lambda _: self.step_size(len(self.size_choices)))

        self.pro_settings = tk.Frame(self.options.content, bg=RAIL)
        self.basic_settings = tk.Frame(self.options.content, bg=RAIL)
        self.basic_settings.pack(fill='x')

        def segment(parent, caption, choices, callback, colors=BLUE_SELECT, extra=False):
            if caption:
                label(parent, caption, 12, MUTED, True).pack(anchor='w', pady=(6, 3))
            row = tk.Frame(parent, bg=RAIL)
            row.pack(fill='x')
            result = {}
            columns = len(choices)
            row.columnconfigure(tuple(range(columns)), weight=1, uniform='choices')
            for col, (name, value, tip) in enumerate(choices):
                option_colors = colors.get(value, BLUE_SELECT) if isinstance(colors, dict) else colors
                button = Button(row, name, lambda v=value: callback(v), width=65, tip=tip, height=42,
                                colors=option_colors)
                button.grid(row=0, column=col, sticky='ew', padx=(0, 4) if col < columns-1 else (0, 0))
                result[value] = button
            if extra:
                result[None] = Button(row, '', lambda: callback(None), width=114, height=42, colors=colors,
                                      tip='Keeps the original source setting.')
                result[None].grid(row=1, column=0, columnspan=columns, sticky='ew', pady=(3, 0))
                result[None].grid_remove()
            return result

        self.codec_buttons = segment(self.pro_settings, 'Codec', [(name, name, codec.tip) for name, codec in CODECS.items()],
                                     lambda v: self.set_option('codec', v),
                                     {'H.264': BLUE_SELECT, 'H.265': MINT_SELECT, 'AV1': VIOLET_SELECT})
        self.codec_note = label(self.pro_settings, '', 10, MINT, anchor='w')
        quality_row = tk.Frame(self.pro_settings, bg=RAIL)
        quality_row.pack(fill='x', pady=(7, 0))
        label(quality_row, 'Quality', 12, MUTED, True).pack(side='left')
        self.quality_text = label(quality_row, '', 12, VIOLET, True)
        self.quality_text.pack(side='right')
        self.quality_scale = QualityScale(self.pro_settings, lambda v: self.set_option('quality', v))
        self.quality_scale.pack(fill='x', pady=(3, 0))
        endpoints = tk.Frame(self.pro_settings, bg=RAIL)
        endpoints.pack(fill='x')
        label(endpoints, 'More detail', 10, MUTED).pack(side='left')
        label(endpoints, 'Smaller file', 10, MUTED).pack(side='right')
        self.size_buttons = segment(self.basic_settings, 'Resolution',
                                    [(name, value, lambda v=value: self.resolution_tip(v)) for value, name in RESOLUTIONS.items()],
                                    lambda v: self.set_option('resolution', v), MINT_SELECT, extra=True)
        res_row = self.size_buttons[720].master
        self.size_buttons[None].grid(row=2)
        self.size_buttons[None].grid_remove()
        for column, (value, name) in enumerate(LOW_RESOLUTIONS.items()):
            button = Button(res_row, name, lambda v=value: self.set_option('resolution', v), height=42,
                            colors=MINT_SELECT, tip=lambda v=value: self.resolution_tip(v))
            button.grid(row=1, column=column*2, columnspan=2, sticky='ew', pady=(4, 0),
                        padx=(0, 4) if not column else 0)
            button.grid_remove()
            self.size_buttons[value] = button

        self.rate_section = tk.Frame(self.basic_settings, bg=RAIL)
        self.rate_section.pack(fill='x')
        self.rate_caption = label(self.rate_section, 'Frame rate', 12, MUTED, True)
        self.rate_caption.pack(anchor='w', pady=(6, 3))
        self.rate_buttons = segment(self.rate_section, None,
                                    [(f'{n} fps', n, lambda n=n: self.fps_tip(n)) for n in EXPORT_FRAME_RATES],
                                    self.select_rate, extra=True)
        presets = self.rate_buttons[15].master
        self.carried_rate_button = Button(presets, '', lambda: None, height=42)
        self.carried_rate_button.grid(row=2, column=0, columnspan=len(EXPORT_FRAME_RATES), sticky='ew', pady=(4, 0))
        self.carried_rate_button.grid_remove()
        self.custom_rate_row = row = tk.Frame(self.rate_section, bg=RAIL)
        self.rate_draft = tk.DoubleVar(value=1.)
        self.rate_drag = None
        self.rate_pause = None
        self.rate_slider = ContinuousScale(row, self.rate_draft)
        self.rate_slider.pack(fill='x', pady=(1, 5))
        self.rate_slider.bind('<Button-1>', self.drag_rate)
        self.rate_slider.bind('<B1-Motion>', self.drag_rate)
        self.rate_slider.bind('<ButtonRelease-1>', self.release_rate)
        self.rate_slider.bind('<Unmap>', self.cancel_rate_drag)
        self.rate_slider.bind('<Left>', lambda _: self.step_rate(-1))
        self.rate_slider.bind('<Right>', lambda _: self.step_rate(1))
        self.rate_slider.bind('<Prior>', lambda _: self.step_rate(1, popular=True))
        self.rate_slider.bind('<Next>', lambda _: self.step_rate(-1, popular=True))
        Tip(self.rate_slider, 'Drag through a short pause at common rates. Reverse to back out of it. Type a decimal to set it directly.')
        self.rate_text = tk.StringVar(value='')
        self.rate_entry = tk.Entry(row, textvariable=self.rate_text, width=8, justify='right', font=(FONT, 11),
                                   bg=FIELD, disabledbackground=FIELD, disabledforeground=DISABLED,
                                   fg=TEXT, insertbackground=TEXT, relief='flat')
        self.rate_entry.pack(side='left', ipady=5)
        self.rate_entry.bind('<Return>', self.commit_rate_entry)
        self.rate_entry.bind('<FocusOut>', self.commit_rate_entry)
        label(row, 'fps', 10, MUTED).pack(side='left', padx=6)
        self.source_rate_button = Button(row, 'Original', lambda: self.set_custom_rate(None), width=96, height=32,
                                         tip='Keep the source video’s original frame timing.')
        self.source_rate_button.pack(side='right')
        self.show_rate_controls()

        preview_area = tk.Frame(body, bg=BG)
        preview_area.pack(side='left', fill='both', expand=True)
        self.drop_message = label(preview_area, choice(DROP_PROMPTS), 24, '#505258', True, justify='center')
        self.drop_message.pack(fill='both', expand=True, padx=24)
        self.drop_message.bind('<Configure>', lambda event: self.drop_message.configure(wraplength=event.width))
        self.comparison = comparison = tk.Frame(preview_area, bg=BG)
        bar = tk.Frame(comparison, bg=BG)
        bar.pack(fill='x', pady=(0, 9))
        label(bar, 'Frame comparison', 15, bold=True).pack(side='left')
        self.busy_button = Button(bar, 'Find busy frame', self.find_busy_frame, width=151, colors=MINT_SELECT,
                                   tip='Finds sustained motion and fine detail. Click again to jump to another busy section.')
        self.busy_button.pack(side='right')

        controls = tk.Frame(comparison, bg=BG)
        controls.pack(side='bottom', fill='x', pady=(12, 3))
        self.zoom_readout = label(controls, '1.0×', 10, ACCENT, width=5, anchor='e')
        self.zoom_readout.pack(side='right', padx=(4, 0))
        Button(controls, '+', lambda: self.viewer.change_zoom(1.25), width=32, height=28,
               tip='Zoom both images in').pack(side='right', padx=(3, 0))
        Button(controls, 'Fit', lambda: self.viewer.fit(), width=38, height=28,
               tip='Reset zoom and position').pack(side='right', padx=(3, 0))
        Button(controls, '−', lambda: self.viewer.change_zoom(.8), width=32, height=28,
               tip='Zoom both images out').pack(side='right', padx=(3, 0))
        self.time_label = label(controls, '00:00.0', 11, MUTED, width=9, anchor='w')
        self.time_label.pack(side='left')
        self.position = tk.DoubleVar(value=0.)
        self.slider = ContinuousScale(controls, self.position)
        self.slider.pack(side='left', fill='x', expand=True, padx=(2, 12))
        self.slider.bind('<Button-1>', self.timeline_seek)
        self.slider.bind('<B1-Motion>', self.timeline_seek)
        self.slider.bind('<ButtonRelease-1>', self.timeline_release)
        self.slider.bind('<Left>', lambda _: self.step_timeline(-1))
        self.slider.bind('<Right>', lambda _: self.step_timeline(1))
        self.slider.bind('<Home>', lambda _: self.step_timeline(-1, edge=True))
        self.slider.bind('<End>', lambda _: self.step_timeline(1, edge=True))
        Tip(self.slider, 'Click to jump directly to a time. Drag to scrub through frames.')

        self.preview_note = label(comparison, 'Scroll to zoom · Drag to pan', 11, MUTED, anchor='w')
        self.preview_note.pack(side='bottom', fill='x', pady=(6, 0))
        views = tk.Frame(comparison, bg=BG)
        views.pack(fill='both', expand=True)
        self.viewer = Comparison(views, self.update_zoom)

        bottom = dock.content
        self.export_button = Button(bottom, 'Export', self.export, primary=True, width=145)
        self.export_button.pack(side='right')
        self.cancel_button = Button(bottom, 'Cancel', self.cancel, width=145)
        self.folder_button = Button(bottom, 'Change folder…', self.choose_folder, width=136)
        self.folder_button.pack(side='right', padx=(0, 9))
        self.folder_text = label(bottom, 'Save beside source', 11, MUTED, anchor='w')
        self.folder_text.pack(side='left', fill='x', expand=True, padx=(3, 9))
        self.folder_text.bind('<Double-Button-1>', lambda _: self.show_folder())
        Tip(self.folder_text, lambda: f'{self.folder}\nDouble-click to open the folder.' if self.folder else '')
        bottom.bind('<Configure>', lambda _: self.update_folder())
        self.show_mode_controls()

    def dark_window(self, window=None):
        try:
            get_parent = ctypes.windll.user32.GetParent
            get_parent.argtypes = [ctypes.c_void_p]
            get_parent.restype = ctypes.c_void_p
            hwnd = get_parent((window or self.root).winfo_id())
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20,
                                                         ctypes.byref(ctypes.c_int(1)), 4)
        except (AttributeError, OSError):
            pass

    def register_drop(self):
        folders = (dnd_directory(), Path(r'C:\Users\Sperglord\AppData\Local\Programs\Python\Python310\Lib\site-packages\tkinterdnd2\tkdnd\win64'))
        for folder in folders:
            if folder.exists():
                self.root.tk.call('lappend', 'auto_path', str(folder))
        self.root.tk.call('package', 'require', 'tkdnd')
        command = self.root.register(self.drop)
        for widget in (self.root, self.drop_target, self.drop_message, *self.viewer.views):
            self.root.tk.call('tkdnd::drop_target', 'register', str(widget), 'DND_Files')
            self.root.tk.call('bind', str(widget), '<<Drop>>', f'{command} %D')

    def drop(self, data):
        files = self.root.tk.splitlist(data)
        if self.in_settings:
            return 'refuse_drop'
        if len(files) == 1 and self.can_edit():
            self.load(Path(files[0]))
            return 'copy'
        if not self.job:
            self.set_status('Drop one video at a time.')
        return 'refuse_drop'

    def set_status(self, text, color=MUTED):
        self.status.configure(text=text, fg=color)

    def build_settings_page(self, parent):
        self.settings_page = page = tk.Frame(parent, bg=BG)
        title = label(page, 'Settings', 22, bold=True)
        title.pack(pady=(9, 20))
        self.theme_obstacles = [title]

        self.theme_card = preferences = Card(page, 20)
        preferences.pack()
        heading = label(preferences.content, 'Preferences', 14, bold=True)
        heading.pack(anchor='w', pady=(0, 8))
        self.theme_obstacles.append(heading)
        fields = (
            ('remember', 'Remember settings'),
            ('tooltips', 'Show tooltips'),
            ('custom_fps', CUSTOM_RATE_TEXT),
            ('lower_resolutions', 'Enable lower resolutions'),
            ('export_beside_source', 'Export beside source'),
            ('open_after_export', 'Open output folder after export'),
        )
        self.setting_switches = {}
        widest_caption = 0
        for key, title in fields:
            row = tk.Frame(preferences.content, bg=PANEL, height=50)
            row.pack(fill='x')
            row.pack_propagate(False)
            caption = label(row, title, 11)
            caption.pack(side='left')
            widest_caption = max(widest_caption, caption.winfo_reqwidth())
            switch = SettingSwitch(row, lambda setting=key: self.toggle_preference(setting))
            switch.pack(side='right')
            self.theme_obstacles.extend((caption, switch))
            self.setting_switches[key] = switch
            if key == 'custom_fps':
                Tip(switch, 'Replace the preset frame-rate buttons in pro mode.')
            if key == 'lower_resolutions':
                Tip(switch, 'Add 360p and 480p to the resolution choices.')

        self.theme_row = theme_row = tk.Frame(preferences.content, bg=PANEL, height=50)
        theme_row.pack(fill='x')
        theme_row.pack_propagate(False)
        self.light_theme_label = label(theme_row, 'Light theme', 11)
        self.light_theme_label.pack(side='left')
        self.theme_obstacles.append(self.light_theme_label)
        self.theme_switch = SettingSwitch(page, self.activate_theme_switch)
        self.theme_switch.bind('<Enter>', self.hover_theme_switch)
        self.reset_theme_switch()
        preferences.configure(width=widest_caption+36+self.theme_switch.winfo_reqwidth()+2*preferences.padding)

        updates = tk.Frame(page, bg=BG)
        updates.pack(pady=(13, 0))
        label(updates, f'Version {VERSION}', 10, MUTED).pack(side='left', padx=(0, 10))
        self.update_button = Button(updates, 'Check for updates', self.check_update, width=145, height=34)
        self.update_button.pack(side='left')
        self.update_source_button = None
        if not REPOSITORY:
            self.update_source_button = Button(updates, 'GitHub source…', self.edit_update_source, width=116, height=34)
            self.update_source_button.pack(side='left', padx=(6, 0))
        self.update_note = label(page, '', 10, MUTED, height=1)
        self.update_note.pack(pady=(3, 0))
        self.theme_obstacles.extend((updates, self.update_note))

        credits = tk.Frame(page, bg=BG)
        credits.pack(side='bottom', fill='x', pady=(0, 10))
        attribution = tk.Frame(credits, bg=BG)
        attribution.pack(anchor='center')
        self.theme_obstacles.append(attribution)
        label(attribution, 'Made by Stooo', 10, MUTED).pack(side='left')
        tk.Frame(attribution, width=1, height=16, bg='#2d2e33').pack(side='left', padx=14)
        Button(attribution, 'Donate', self.donate, width=100, height=32, leading=('♥', '#ed6474')).pack(side='left')

    def reset_theme_switch(self):
        self.theme_armed = False
        self.theme_switch.configure(bg=PANEL)
        self.theme_switch.place(in_=self.theme_row, relx=1, x=-22, rely=.5, y=0, anchor='center')
        tk.Misc.tkraise(self.theme_switch)

    def activate_theme_switch(self):
        if not self.theme_armed:
            self.theme_armed = True
            self.jump_theme_switch()

    def hover_theme_switch(self, _event):
        if self.theme_armed:
            self.jump_theme_switch()

    def jump_theme_switch(self):
        page = self.settings_page
        switch = self.theme_switch
        left, top = page.winfo_rootx(), page.winfo_rooty()
        width, height = page.winfo_width(), page.winfo_height()
        half_w, half_h = switch.winfo_width()//2, switch.winfo_height()//2
        cx = switch.winfo_rootx()-left+half_w
        cy = switch.winfo_rooty()-top+half_h

        def bounds(widget):
            x, y = widget.winfo_rootx()-left, widget.winfo_rooty()-top
            return x, y, x+widget.winfo_width(), y+widget.winfo_height()

        def overlaps(x, y, box):
            l, t, r, b = box
            return x+half_w > l and x-half_w < r and y+half_h > t and y-half_h < b

        obstacles = [bounds(widget) for widget in self.theme_obstacles]
        card = bounds(self.theme_card)
        l, t, r, b = bounds(self.theme_card.content)
        for _ in range(40):
            angle, distance = uniform(0, tau), uniform(70, 94)
            x, y = round(cx+distance*cos(angle)), round(cy+distance*sin(angle))
            if not (half_w+4 <= x <= width-half_w-4 and half_h+4 <= y <= height-half_h-4):
                continue
            if any(overlaps(x, y, box) for box in obstacles):
                continue
            on_card = l+half_w <= x <= r-half_w and t+half_h <= y <= b-half_h
            if overlaps(x, y, card) and not on_card:
                continue
            switch.configure(bg=PANEL if on_card else BG)
            switch.place(in_=page, relx=x/width, rely=y/height, x=0, y=0, anchor='center')
            return

    def toggle_preference(self, key):
        self.apply_settings({**self.preferences, key: not self.preferences[key]})

    def open_settings(self):
        if self.update_cancel is not None or (not self.in_settings and not self.can_edit()):
            return
        self.in_settings = not self.in_settings
        if self.in_settings:
            self.main_page.pack_forget()
            self.open_button.pack_forget()
            self.settings_page.pack(fill='both', expand=True)
        else:
            self.reset_theme_switch()
            self.settings_page.pack_forget()
            self.open_button.pack(side='right', before=self.settings_button)
            self.main_page.pack(fill='both', expand=True)
        self.refresh()

    def apply_settings(self, choices):
        changed_outputs = any(choices[key] != self.preferences[key] for key in ('custom_fps', 'lower_resolutions'))
        if self.file and choices['export_beside_source'] != self.preferences['export_beside_source']:
            self.folder = self.file.path.parent if choices['export_beside_source'] else None
        had_remember = self.preferences['remember']
        rate = self.rates.get(self.rate_key)
        self.preferences.update(choices)
        self.root.tooltips_enabled = choices['tooltips']
        if not choices['tooltips']:
            for tip in tuple(self.root.tips):
                tip.hide()
        if changed_outputs:
            self.show_rate_controls()
            if self.file:
                self.configure_output_options(rate)
                self.last_rate = self.rates[self.rate_key]
                self.request_preview()
        if had_remember or choices['remember']:
            self.persist_preferences()
        self.refresh()

    def persist_preferences(self):
        try:
            save_settings({**self.preferences, 'mode': self.mode, 'codec': self.codec, 'quality': self.quality,
                           'resolution': self.resolution, 'rate': str(self.last_rate) if self.last_rate else None,
                           'preview_speed': self.performance, 'update_repository': self.update_repository})
        except OSError as error:
            messagebox.showwarning('Settings', f'Could not save your settings.\n{error}', parent=self.root)

    def edit_update_source(self):
        source = simpledialog.askstring('GitHub update source', 'Enter the GitHub repository URL or owner/repository.',
                                        initialvalue=self.update_repository, parent=self.root)
        if source is None:
            return False
        repository = repository_slug(source)
        if not repository:
            messagebox.showinfo('GitHub update source', 'Enter a GitHub repository URL or owner/repository.',
                                parent=self.root)
            return False
        self.update_repository = repository
        self.available_update = None
        self.update_button.update_state(text='Check for updates')
        self.update_note.configure(text=repository)
        self.persist_preferences()
        return True

    def check_update(self):
        if self.checking_update or self.update_cancel is not None:
            return
        if self.available_update:
            self.download_update()
            return
        if not self.update_repository and not self.edit_update_source():
            return
        repository = self.update_repository
        self.checking_update = True
        self.update_button.update_state(enabled=False, text='Checking…')
        if self.update_source_button:
            self.update_source_button.update_state(enabled=False)

        def lookup():
            try:
                self.events.put(('update-check', (find_update(repository), None)))
            except UpdateError as error:
                self.events.put(('update-check', (None, str(error))))

        Thread(target=lookup, daemon=True).start()

    def show_update_result(self, result, error):
        self.checking_update = False
        self.available_update = result
        self.update_button.update_state(enabled=True, text='Update and restart' if result else 'Check for updates')
        if self.update_source_button:
            self.update_source_button.update_state(enabled=True)
        self.update_note.configure(text=error or (f'Version {result.version} is available.' if result else 'You’re up to date.'))

    def download_update(self):
        if not getattr(sys, 'frozen', False):
            self.update_note.configure(text='Open the portable EXE to install an update.')
            return
        original = Path(sys.executable).resolve()
        update = self.available_update
        cancelled = self.update_cancel = Event()
        self.update_button.update_state(enabled=False, text='Downloading…')
        self.settings_button.update_state(enabled=False)
        if self.update_source_button:
            self.update_source_button.update_state(enabled=False)

        def download():
            try:
                stage = stage_update(update, original, cancelled, lambda n: self.events.put(('update-progress', n)))
                self.events.put(('update-staged', (stage, original, None)))
            except UpdateError as error:
                self.events.put(('update-staged', (None, original, str(error))))

        Thread(target=download, daemon=True).start()

    def finish_update_download(self, staged, original, error):
        self.update_cancel = None
        if staged and not self.closing:
            try:
                video = [self.file.path] if self.file else []
                spawn_exe(staged, '--install-update', original, os.getpid(), *video)
            except OSError:
                error = 'Could not start the update. Try again.'
            else:
                self.root.after_idle(self.close)
                return
        if staged:
            try:
                discard_stage(staged.parent)
            except OSError:
                pass
        if not self.closing:
            self.show_update_result(self.available_update, error or 'Download cancelled.')
            self.refresh()

    def donate(self):
        address = DONATE_URL
        if not address:
            blank = Path(self.session.name) / 'donate.html'
            blank.write_text('<!doctype html><meta charset="utf-8"><title>Donate</title>', encoding='utf-8')
            address = blank.as_uri()
        if not webbrowser.open_new_tab(address):
            messagebox.showinfo('Donate', 'Could not open your browser.', parent=self.root)

    def open_file(self):
        if self.in_settings or not self.can_edit():
            return
        filename = filedialog.askopenfilename(parent=self.root, title='Open video',
            filetypes=[('Video files', '*.mp4 *.mkv *.mov *.avi *.wmv *.m4v *.webm *.mts *.ts *.mxf *.mpg *.mpeg *.flv'),
                       ('All files', '*.*')])
        if filename:
            self.load(Path(filename))

    def load(self, path):
        if not path.is_file():
            self.set_status('Choose a local video file.')
            return
        if self.prepare_action(lambda: self.load(path)):
            return

        def read(job):
            return probe(job, path)

        self.start('Reading video…', read, self.loaded, 'load')

    def loaded(self, file):
        self.file = file
        self.folder = file.path.parent if self.preferences['export_beside_source'] else None
        self.drop_message.pack_forget()
        self.comparison.pack(fill='both', expand=True)
        self.configure_output_options(self.last_rate if self.preferences['remember'] else None)
        self.timestamp = round(file.duration / 2, 3) if file.duration else 0.
        self.busy_frames = ()
        self.busy_index = 0
        if self.proxy is not None:
            self.proxy.path.unlink(missing_ok=True)
        self.proxy = None
        self.proxy_complete = False
        self.proxy_frame = None
        self.original_at = None
        self.position.set(self.timestamp)
        frame = float(1/(file.fps or 30))
        self.slider.limits(0., max(.001, file.duration - min(frame, file.duration / 3)))
        self.time_label.configure(text=clock(self.timestamp))
        name = file.path.name
        self.file_name.configure(text=name if len(name) < 105 else name[:61] + '…' + name[-32:])
        runtime = clock(file.duration) if file.duration else 'Unknown length'
        audio = f'{file.audio_tracks} audio track' + ('s' if file.audio_tracks != 1 else '')
        size = f'{file.bytes/1e9:.2f} GB' if file.bytes >= 1e9 else f'{file.bytes/1e6:.1f} MB'
        self.file_info.configure(text=f'{file.width}×{file.height}   ·   {reported_rate_label(file.fps)} fps   ·   '
                                      f'{runtime}   ·   {size}   ·   {file.codec}   ·   {audio}')
        self.viewer.fit()
        self.viewer.captions[0].configure(text='Original')
        self.viewer.placeholder(0, 'Reading frame…')
        self.reset_samples()
        self.set_status('Reading source frame…')
        self.start_proxy()
        self.request_original(immediate=True)
        self.request_preview(immediate=True)

    def configure_output_options(self, preferred):
        self.rate_pause = None
        source = self.file.fps
        if self.uses_rate_slider():
            self.original_rate = self.rate_key = None
            self.rates = {None: preferred if preferred and source and preferred <= source else None}
            low, high = float(min(1, source or 1)), float(source or 1)
            self.rate_slider.limits(low, high, tuple(rate for rate in COMMON_FRAME_RATES if low < rate < high))
            self.sync_custom_rate()
        else:
            self.rates, self.original_rate = frame_rate_options(source)
            self.rate_key = self.original_rate
            if preferred and source and preferred <= source:
                if self.preferences['custom_fps'] and preferred not in self.rates.values() and preferred != source:
                    self.rates[preferred] = preferred
                    self.rate_key = preferred
                else:
                    self.rate_key = min(self.rates, key=lambda key: abs((self.rates[key] or source)-preferred))
        self.resolutions = resolution_options(self.file, self.preferences['lower_resolutions'])
        native = resolution_size(self.file, None)
        self.original_resolution = next(key for key, dimensions in self.resolutions.items() if dimensions == native)
        if self.resolution not in self.resolutions:
            self.resolution = 1080 if 1080 in self.resolutions else self.original_resolution
        self.rebuild_size_choices()

    def rebuild_size_choices(self):
        self.pro_size_choices = ranked_size_choices(self.file, self.resolutions, self.rates)
        self.ez_size_choices = {}
        for choice in self.pro_size_choices:
            _, settings, rate_key = choice
            self.ez_size_choices.setdefault((settings.resolution, rate_key), []).append(choice)
        self.update_size_choices()

    def show_rate_controls(self):
        presets = self.rate_buttons[15].master
        custom = self.uses_rate_slider()
        self.rate_caption.configure(text=CUSTOM_RATE_TEXT if custom else 'Frame rate')
        if custom:
            presets.pack_forget()
            self.custom_rate_row.pack(fill='x')
        else:
            self.custom_rate_row.pack_forget()
            presets.pack(fill='x')

    def uses_rate_slider(self):
        return self.mode == 'pro' and self.preferences['custom_fps']

    def sync_custom_rate(self):
        rate = self.rates[self.rate_key]
        value = rate or self.file.fps
        self.rate_draft.set(float(value or 1))
        self.rate_text.set(reported_rate_label(value) if value else '')

    def set_custom_rate(self, rate):
        if not self.file or not self.can_edit() or not self.uses_rate_slider():
            return
        self.rate_pause = None
        if rate is not None:
            source = self.file.fps
            if not source:
                return
            rate = min(source, max(min(1, source), rate))
            rate = None if rate == source else rate
        changed = self.rates[None] != rate
        self.rates[None] = self.last_rate = rate
        self.sync_custom_rate()
        if changed:
            self.rebuild_size_choices()
            self.request_preview()
            self.refresh()

    def drag_rate(self, event):
        if not self.can_edit() or not self.file or not self.file.fps or not self.uses_rate_slider():
            return 'break'
        width = max(1, self.rate_slider.winfo_width()-14)
        source = float(self.file.fps)
        start = min(1., source)
        scale = (source-start)/width
        if self.rate_drag is None:
            previous = self.rate_draft.get()
            value = start + (source-start)*min(1., max(0., (event.x-7)/width))
            if abs(previous-value) <= 7*scale:
                value = previous
            pause = self.rate_pause[1] if self.rate_pause and value == self.rate_pause[0] else None
            self.rate_drag = RateDrag(value, event.x, pause)
            self.rate_slider.focus_set()
            self.rate_slider.update_state(True, dragging=True)
        else:
            value = self.rate_drag.move(event.x, scale, self.rate_slider.stops, start, source)
        self.rate_draft.set(value)
        self.rate_text.set(reported_rate_label(self.file.fps) if value == source
                           else reported_rate_label(Fraction(round(value*100), 100)))
        self.refresh_estimate()
        return 'break'

    def release_rate(self, event):
        if self.rate_drag is not None:
            self.drag_rate(event)
            drag = self.rate_drag
            self.rate_drag = None
            self.rate_slider.update_state(self.rate_slider.enabled)
            self.commit_rate_entry()
            self.rate_pause = (drag.value, drag.pause_position) if drag.pause_position is not None else None
            self.refresh_estimate()
        return 'break'

    def cancel_rate_drag(self, _event):
        if self.rate_drag is not None and not self.closing:
            self.rate_drag = None
            self.rate_slider.update_state(self.rate_slider.enabled)
            self.sync_custom_rate()
            self.refresh_estimate()

    def commit_rate_entry(self, _event=None):
        if self.file and self.file.fps and self.can_edit() and self.uses_rate_slider() and self.rate_drag is None:
            text = self.rate_text.get().strip().replace(',', '.')
            value = fraction(text)
            if value is not None:
                rounded = Fraction(round(value * 100), 100)
                self.set_custom_rate(None if text == reported_rate_label(self.file.fps) else rounded)
            else:
                self.sync_custom_rate()
        return 'break'

    def step_rate(self, direction, *, popular=False):
        if self.file and self.file.fps and self.can_edit() and self.uses_rate_slider():
            source = self.file.fps
            rate = self.rates[None] or source
            if popular:
                stops = [Fraction(stop) for stop in COMMON_FRAME_RATES if stop <= source]
                if direction > 0:
                    rate = next((stop for stop in stops if stop > rate), source)
                else:
                    rate = next((stop for stop in reversed(stops) if stop < rate), min(1, source))
            else:
                rate = Fraction(round((rate+Fraction(direction, 10))*100), 100)
            self.set_custom_rate(rate)
        return 'break'

    def fps_tip(self, target):
        if self.file is None:
            return 'Open a video to see the available frame rates.'
        if target not in self.rates:
            return f'The source is {rate_label(self.file.fps)} fps. This option would add frames.'
        actual = self.rates[target]
        if actual is None:
            return 'Keeps the source frame timing.'
        return f'Exports at {rate_label(actual)} fps. Drops frames to reduce motion smoothness and file size.'

    def resolution_tip(self, target):
        if self.file is None:
            return f'{(RESOLUTIONS | LOW_RESOLUTIONS)[target]} · Open a video to see the available sizes.'
        w, h = resolution_size(self.file, target)
        if target not in self.resolutions:
            return f'{w}×{h} would be larger than the source.'
        if target == self.original_resolution:
            return f'{w}×{h} matches the source resolution.'
        return f'Exports at {w}×{h}. Preserves the whole picture and fits it into this frame.'

    def show_mode_controls(self):
        self.size_slider, self.size_position, self.size_readout = self.size_controls[self.mode]
        if self.mode == 'pro':
            self.target_controls.pack_forget()
            self.pro_estimate.pack(side='bottom', fill='x', padx=14, pady=(7, 11), before=self.options)
            self.pro_settings.pack(fill='x', before=self.basic_settings)
        else:
            self.pro_estimate.pack_forget()
            self.pro_settings.pack_forget()
            self.target_controls.pack(fill='x', before=self.basic_settings)
        self.options.canvas.yview_moveto(0.)

    def set_mode(self, mode):
        if mode == self.mode or not self.can_edit():
            return
        preferred = self.rates.get(self.rate_key)
        self.mode = mode
        self.size_dragging = False
        self.rate_drag = None
        self.show_mode_controls()
        self.show_rate_controls()
        if self.file and self.preferences['custom_fps']:
            self.configure_output_options(preferred)
        else:
            self.update_size_choices()
        self.request_preview()
        self.refresh()

    def update_size_choices(self):
        if self.mode == 'ez':
            self.size_choices = self.ez_size_choices.get((self.resolution, self.rate_key), [])
        else:
            self.size_choices = self.pro_size_choices
        self.size_indices = {(settings, rate_key): index
                             for index, (_, settings, rate_key) in enumerate(self.size_choices)}
        self.size_position.set(0.)

    def select_rate(self, target):
        if target not in self.rates or target == self.rate_key:
            return
        self.rate_key = target
        self.last_rate = self.rates[target]
        if self.mode == 'ez':
            self.update_size_choices()
        self.request_preview()
        self.refresh()

    def set_option(self, field, value):
        if self.mode == 'ez' and field != 'resolution':
            return
        if getattr(self, field) != value:
            if field == 'resolution' and value not in self.resolutions:
                return
            setattr(self, field, value)
            if self.mode == 'ez':
                self.update_size_choices()
            self.request_preview()
            self.refresh()

    def set_speed(self, slots):
        self.performance = slots
        self.pump_previews()
        self.refresh()

    def select_size(self, index):
        _, settings, rate_key = self.size_choices[index]
        if settings != self.get_settings() or self.rate_key != rate_key:
            if self.rate_key != rate_key:
                self.rate_pause = None
            self.codec, self.quality, self.resolution = settings.codec, settings.quality, settings.resolution
            self.rate_key = rate_key
            self.last_rate = self.rates[rate_key]
            self.request_preview()
            self.refresh()

    def drag_size(self, event):
        if self.size_choices and self.can_edit():
            self.size_slider.focus_set()
            self.size_dragging = True
            position = self.size_slider.track_fraction(event.x)
            self.select_size(int(position * (len(self.size_choices)-1) + .5))
        return 'break'

    def release_size(self, event):
        if self.size_dragging:
            self.drag_size(event)
            self.size_dragging = False
            if self.preview_pending:
                self.request_preview(immediate=True)
        return 'break'

    def step_size(self, delta):
        if self.size_choices and self.can_edit():
            index = round(self.size_position.get()) + delta
            self.select_size(min(len(self.size_choices)-1, max(0, index)))
        return 'break'

    def get_settings(self):
        return Settings(self.codec, self.quality, self.resolution)

    def output_fps_text(self, rate):
        actual = rate or self.file.fps
        if rate is not None and self.preferences['custom_fps']:
            return f'{reported_rate_label(rate)} fps'
        return f'{rate_label(actual)} fps' if actual else 'Source cadence'

    def show_folder(self):
        if self.folder:
            try:
                os.startfile(str(self.folder))
            except OSError as error:
                self.set_status(str(error))

    def choose_folder(self):
        initial = self.folder or (self.file.path.parent if self.file else None)
        folder = filedialog.askdirectory(parent=self.root, initialdir=initial, title='Choose output folder', mustexist=True)
        if folder:
            self.folder = Path(folder)
            self.update_folder()

    def update_folder(self):
        if self.folder is None:
            self.folder_text.configure(text='Save beside source' if self.preferences['export_beside_source']
                                       else 'Choose an output folder')
            return
        width = self.folder_text.winfo_width()
        path = str(self.folder)
        max_chars = max(16, int(width / 7.5))
        text = path if len(path) <= max_chars else '…' + path[-max_chars+1:]
        self.folder_text.configure(text=f'Save to  {text}')

    def update_zoom(self, zoom):
        self.zoom_readout.configure(text=f'{zoom:.1f}×')

    def position_changed(self, value):
        self.time_label.configure(text=clock(float(value)))
        if self.can_edit():
            self.start_proxy()
            self.show_scrub_frame()
            self.request_original()
            self.request_preview(timeline=True)
            self.refresh_estimate()

    def preview_time(self):
        return round(self.position.get(), 3)

    def timeline_seek(self, event):
        if not self.file or not self.can_edit() or not self.slider.enabled:
            return 'break'
        self.slider.focus_set()
        inset = 7
        width = max(1, self.slider.winfo_width()-2*inset)
        position = min(1., max(0., (event.x-inset)/width)) * self.slider.maximum
        self.position.set(position)
        self.position_changed(position)
        return 'break'

    def step_timeline(self, direction, *, edge=False):
        if self.slider.enabled and self.can_edit():
            if edge:
                seconds = self.slider.maximum if direction > 0 else 0.
            else:
                seconds = min(self.slider.maximum, max(0., self.position.get()+direction))
            self.position.set(seconds)
            self.position_changed(seconds)
        return 'break'

    def timeline_release(self, event):
        self.timeline_seek(event)
        if self.file and self.can_edit():
            self.request_original(immediate=True)
            self.request_preview(immediate=True, timeline=True)
        return 'break'

    def reset_samples(self):
        self.previews = self.pool.set_frame(self.file, self.timestamp).entries
        self.preview_key = None

    def start_proxy(self):
        if self.proxy_task or self.proxy_complete or not self.file or not self.file.duration:
            return
        media = self.file
        if self.proxy is None:
            target = Path(self.session.name) / f'scrub-{id(media)}.raw'
            self.proxy = ScrubProxy.create(media, target)
        proxy = self.proxy
        job = Job(background=True)
        self.proxy_task = job

        def work():
            success = False
            try:
                self.engine.create_scrub_proxy(job, media, proxy)
                success = True
            except Exception:
                # The exact-frame path still works if a source cannot build its proxy.
                pass
            self.events.put(('scrub-proxy', (job, success)))

        Thread(target=work, daemon=True).start()

    def show_scrub_frame(self):
        at = self.preview_time()
        if self.original_at == at or not self.proxy:
            return
        cached = self.proxy.read(at)
        if cached is None:
            return
        index, pixels = cached
        if self.proxy_frame == index:
            return
        image = Frame.from_bgr(self.proxy.width, self.proxy.height, pixels)
        self.original_at = None
        self.proxy_frame = index
        self.viewer.load(0, image)
        self.viewer.captions[0].configure(text='Original · Scrubbing')

    def request_original(self, immediate=False):
        if not self.file or self.closing:
            return
        at = self.preview_time()
        if self.original_at == at:
            return
        if self.original_task is not None:
            job, previous_at = self.original_task
            if previous_at == at and not job.cancelled.is_set():
                return
            job.cancel()
        if self.original_timer is not None:
            self.root.after_cancel(self.original_timer)
            self.original_timer = None
        self.original_pending = True
        if immediate:
            self.original_frame()
        else:
            self.original_timer = self.root.after(42, self.original_delay_elapsed)

    def original_delay_elapsed(self):
        self.original_timer = None
        self.original_frame()

    def original_frame(self):
        if not self.original_pending or self.original_task or self.original_timer or not self.can_edit():
            return
        self.original_pending = False
        media, at = self.file, self.preview_time()
        if not media or at == self.original_at:
            return
        job = Job()
        self.original_task = (job, at)

        def work():
            image = None
            try:
                with TemporaryDirectory(dir=self.session.name, prefix='original-') as folder:
                    result = self.engine.still(job, media, at, Path(folder) / 'source.bmp')
                    image = Frame.open(result)
            except Exception:
                pass
            self.events.put(('source-frame', (job, at, image)))

        Thread(target=work, daemon=True).start()

    def display_preview(self, settings, rate):
        key = (settings, rate)
        if self.preview_key != key:
            preview = self.previews[key]
            self.viewer.load(0, Frame.open(preview.before))
            self.viewer.load(1, Frame.open(preview.after))
            self.original_at, self.proxy_frame = self.timestamp, None
            self.viewer.captions[0].configure(text='Original')
            self.preview_key = key
        self.update_preview_note(settings, rate)

    def update_preview_note(self, settings, rate):
        width, height = shape(self.file, settings)
        self.preview_note.configure(text=f'{PRESETS[settings.quality].label} · {settings.codec} · '
                                         f'{width}×{height} · {self.output_fps_text(rate)}')

    def sync_preview_position(self):
        at = self.preview_time()
        if at != self.timestamp:
            self.timestamp = at
            self.time_label.configure(text=clock(at))
            self.reset_samples()

    def can_edit(self):
        return self.next_action is None and self.kind not in ('load', 'export', 'scan') and not self.closing

    def clear_preview_request(self):
        if self.preview_timer is not None:
            self.root.after_cancel(self.preview_timer)
            self.preview_timer = None
        self.preview_pending = False

    def stop_original(self):
        if self.original_timer is not None:
            self.root.after_cancel(self.original_timer)
            self.original_timer = None
        self.original_pending = False
        if self.original_task:
            self.original_task[0].cancel()

    def workers_active(self):
        return bool(self.pool.running or self.original_task or self.proxy_task)

    def prepare_action(self, action):
        """Pause background resources before a foreground scan, export, or new file."""
        if self.next_action is not None or not self.can_edit():
            return True
        self.clear_preview_request()
        self.pool.pause()
        self.stop_original()
        if self.proxy_task:
            self.proxy_task.cancel()
        if self.workers_active():
            self.next_action = action
            self.set_status('Stopping background previews…')
            self.refresh()
            return True
        return False

    def preview_selection(self):
        return (self.get_settings(), self.rates[self.rate_key]) if self.file else None

    def preview_choices(self):
        selection = self.preview_selection()
        if not selection:
            return []
        if self.mode == 'ez' and self.size_choices:
            settings, rate = selection
            selected = self.size_indices[(settings, self.rate_key)]
            nearest = sorted(range(len(self.size_choices)), key=lambda index: abs(index-selected))
            return [(self.size_choices[index][1], rate) for index in nearest]
        return self.pool.choices(*selection)

    def request_preview(self, immediate=False, timeline=False):
        if not self.file or not self.can_edit():
            return
        at = self.preview_time()
        key = self.preview_selection()
        time_changed = at != self.timestamp
        if time_changed:
            self.pool.pause()
        else:
            self.pool.cancel_other_choices(self.preview_choices())
        self.update_preview_note(*key)
        if not time_changed and key in self.previews:
            self.display_preview(*key)
        elif self.preview_key is not None or time_changed or self.preview_pending is False:
            self.preview_key = None
            if self.size_dragging:
                message = 'Release to preview…'
            else:
                message = 'Waiting for selected time…' if time_changed else 'Encoding selected preview…'
            self.viewer.placeholder(1, message)
        self.clear_preview_request()
        self.preview_pending = True
        if self.size_dragging:
            return
        if immediate or not time_changed and (not self.pool.running or key in self.previews):
            self.kick_preview()
        else:
            self.preview_timer = self.root.after(165 if timeline or time_changed else 92, self.preview_delay_elapsed)

    def preview_delay_elapsed(self):
        self.preview_timer = None
        self.kick_preview()

    def kick_preview(self):
        if not self.preview_pending or self.preview_timer or self.size_dragging or self.job or not self.can_edit():
            return
        self.preview_pending = False
        self.sync_preview_position()
        self.pool.paused = False
        key = self.preview_selection()
        if key in self.previews:
            self.display_preview(*key)
        elif key:
            self.viewer.placeholder(1, 'Encoding selected preview…')
        self.pump_previews()

    def pump_previews(self):
        if not self.file or not self.can_edit() or self.size_dragging or self.preview_pending:
            return
        if self.preview_time() != self.timestamp:
            return
        slots = self.performance if self.mode == 'pro' else 2
        self.pool.pump(self.preview_choices(), self.preview_selection(), slots)
        self.update_cache_status()

    def update_cache_status(self):
        cache = self.pool.frame
        if not self.file or cache is None:
            self.cache_label.configure(text='')
            return
        if self.preview_time() != self.timestamp:
            self.cache_label.configure(text='Seeking…')
            return
        choices = set(self.preview_choices())
        if not choices:
            self.cache_label.configure(text='')
            return
        total = len(choices)
        completed = len(choices & cache.completed)
        unavailable = len(choices & cache.failed.keys())
        active = sum(run.cache is cache and run.key in choices and not run.job.cancelled.is_set()
                     for run in self.pool.running.values())
        status = f'Previews  {completed}/{total}'
        if active:
            status += f'   ·   {active} encoding'
        elif completed + unavailable == total:
            status += f'   ·   {unavailable} unavailable' if unavailable else '   ·   Ready'
        self.cache_label.configure(text=status)

    def find_busy_frame(self):
        if not self.file or not self.file.duration or not self.can_edit():
            return
        if self.busy_frames:
            if len(self.busy_frames) == 1:
                self.set_status('No other busy section found.')
                return
            self.busy_index = (self.busy_index+1) % len(self.busy_frames)
            if abs(self.busy_frames[self.busy_index] - self.preview_time()) < .1:
                self.busy_index = (self.busy_index+1) % len(self.busy_frames)
            self.jump_to_busy_frame()
            return
        if self.prepare_action(self.find_busy_frame):
            return
        media = self.file

        def work(job):
            return self.engine.find_busy_frames(job, media, lambda value: self.events.put(('scan-progress', value)))

        self.start('Scanning for motion and detail…', work, self.busy_scan_done, 'scan')

    def busy_scan_done(self, timestamps):
        self.busy_frames, self.busy_index = timestamps, 0
        self.jump_to_busy_frame()

    def jump_to_busy_frame(self):
        seconds = self.busy_frames[self.busy_index]
        self.position.set(min(seconds, self.slider.maximum))
        time = clock(self.position.get())
        self.time_label.configure(text=time)
        self.set_status(f'Busy section {self.busy_index+1}/{len(self.busy_frames)} at {time}.')
        self.show_scrub_frame()
        self.request_original(immediate=True)
        self.request_preview(immediate=True, timeline=True)
        self.refresh_estimate()

    def export(self):
        if not self.file or not self.can_edit():
            return
        if self.folder is None:
            self.choose_folder()
            if self.folder is None:
                return
        if self.prepare_action(self.export):
            return
        media, settings, folder = self.file, self.get_settings(), self.folder
        rate = self.rates[self.rate_key]

        def work(job):
            return self.engine.export(job, media, settings, rate, folder,
                                      lambda seconds: self.events.put(('progress', seconds)), self.worker_status,
                                      fps_label=reported_rate_label(rate) if rate and self.preferences['custom_fps'] else None)

        def done(path):
            self.set_status(f'Saved video  ·  {path.stat().st_size/1e6:.1f} MB', SUCCESS)
            self.request_preview()
            if self.preferences['open_after_export']:
                self.show_folder()

        self.start('Exporting video…', work, done, 'export')

    def start(self, status, work, done, kind):
        job = self.job = Job()
        self.kind, self.done = kind, done
        self.set_status(status)
        if kind in ('export', 'scan'):
            self.progress.configure(value=0)
            self.progress.place(relx=1, x=-165, rely=.5, anchor='e')
        self.refresh()
        if kind == 'export':
            self.render_animation.show()
        else:
            self.render_animation.hide()

        def run():
            try:
                self.events.put(('done', work(job)))
            except Cancelled:
                self.events.put(('cancel', None))
            except Exception as error:
                self.events.put(('error', str(error)))

        Thread(target=run, daemon=True).start()

    def worker_status(self, message):
        self.events.put(('status', message))

    def poll(self):
        self.poll_timer = None
        try:
            while True:
                event, data = self.events.get_nowait()
                if event == 'status':
                    if not self.next_action:
                        self.set_status(data)
                elif event == 'update-check':
                    if not self.closing:
                        self.show_update_result(*data)
                elif event == 'update-progress':
                    if not self.closing:
                        self.update_note.configure(text=f'Downloading update… {data}%')
                elif event == 'update-staged':
                    self.finish_update_download(*data)
                elif event == 'queued-preview':
                    identifier, result, error = data
                    selection = self.preview_selection()
                    key = self.pool.finish(identifier, result, error, selection)
                    if (key is not None and key == selection and self.can_edit() and
                            self.preview_time() == self.timestamp):
                        if key in self.previews:
                            self.display_preview(*key)
                        elif error:
                            self.viewer.placeholder(1, 'Could not encode selected preview')
                    if not self.closing:
                        self.refresh()
                elif event == 'source-frame':
                    job, at, image = data
                    if self.original_task and self.original_task[0] is job:
                        self.original_task = None
                    if (image is not None and not job.cancelled.is_set() and self.can_edit()
                            and self.preview_time() == at and self.original_at != at):
                        self.original_at, self.proxy_frame = at, None
                        self.viewer.captions[0].configure(text='Original')
                        self.viewer.load(0, image)
                        if self.status.cget('text') == 'Reading source frame…':
                            self.set_status('Ready')
                elif event == 'scrub-proxy':
                    job, complete = data
                    if self.proxy_task is job:
                        self.proxy_task = None
                        self.proxy_complete = complete or not job.cancelled.is_set()
                    if not self.closing:
                        self.show_scrub_frame()
                elif event == 'scan-progress':
                    percent = min(99, int(data * 100))
                    self.progress.configure(value=percent)
                    self.set_status(f'Scanning for motion and detail…  {percent}%')
                elif event == 'progress':
                    duration = self.file.duration
                    if duration:
                        fraction = min(.999, max(0., data / duration))
                        percent = int(fraction*100)
                        self.progress.configure(value=percent)
                        self.set_status(f'Exporting…  {percent}%')
                        self.render_animation.seek(fraction)
                    else:
                        self.set_status(f'Exporting…  {clock(data)}')
                else:
                    done = self.done
                    if self.kind == 'export':
                        if event == 'done' and not self.closing:
                            self.render_animation.complete()
                        else:
                            self.render_animation.hide()
                    self.job = self.done = None
                    self.kind = ''
                    self.progress.place_forget()
                    if self.closing:
                        continue
                    if event == 'done':
                        done(data)
                    elif event == 'error':
                        self.set_status('Could not complete the operation.', '#e7aa9c')
                        messagebox.showerror('Clip Compress', data, parent=self.root)
                        self.request_preview()
                    else:
                        self.set_status('Cancelled.')
                        self.request_preview()
                    self.refresh()
        except Empty:
            pass
        if self.closing and self.update_cancel is None and not self.job and not self.workers_active():
            self.finish_close()
            return
        if self.next_action and not self.job and not self.workers_active() and not self.closing:
            action, self.next_action = self.next_action, None
            action()
        elif not self.closing:
            self.original_frame()
            self.kick_preview()
            self.pump_previews()
        self.poll_timer = self.root.after(70, self.poll)

    def refresh(self):
        busy = self.job is not None
        editable = self.can_edit()
        loaded = self.file is not None
        self.mode_toggle.update_state(self.mode, editable)
        self.open_button.update_state(enabled=editable)
        self.settings_button.update_state(enabled=self.update_cancel is None and (editable or self.in_settings),
                                          text='Back' if self.in_settings else 'Settings')
        for key, switch in self.setting_switches.items():
            switch.update_state(self.preferences[key])
        self.folder_button.update_state(enabled=loaded and editable)
        foreground = busy or self.next_action is not None
        if self.mode == 'pro' and not foreground:
            self.speed_controls.place(relx=1, x=-165, rely=.5, anchor='e')
        else:
            self.speed_controls.place_forget()
        if foreground and not self.cancel_button.winfo_manager():
            self.cancel_button.pack(side='right', before=self.folder_button, padx=(0, 8))
        elif not foreground:
            self.cancel_button.pack_forget()
        self.slider.update_state(editable and loaded and self.file.duration > .2)
        size_enabled = editable and bool(self.size_choices)
        self.size_slider.update_state(max(1, len(self.size_choices)-1), size_enabled)
        self.export_button.update_state(enabled=loaded and editable)
        self.busy_button.update_state(enabled=editable and loaded and bool(self.file.duration))
        source_codec = self.file.codec if loaded else None
        matched_codec = next((name for name, codec in CODECS.items() if source_codec in codec.source_names), None)
        for value, button in self.codec_buttons.items():
            button.update_state(enabled=editable, active=value == self.codec,
                                subtitle='Original' if value == matched_codec else '')
        if source_codec and matched_codec is None:
            self.codec_note.configure(text=f'{source_codec} · Original')
            self.codec_note.pack(after=self.codec_buttons['H.264'].master, fill='x', pady=(3, 0))
        else:
            self.codec_note.pack_forget()
        self.quality_text.configure(text=PRESETS[self.quality].label)
        self.quality_scale.update_state(self.quality, editable)
        for value, button in self.size_buttons.items():
            shown = value in self.resolutions
            native = loaded and value == self.original_resolution and shown
            if value in LOW_RESOLUTIONS:
                if self.preferences['lower_resolutions']:
                    button.grid()
                else:
                    button.grid_remove()
            if value is None:
                if shown:
                    width, height = self.resolutions[None]
                    button.grid()
                    button.update_state(text=f'{width}×{height}')
                else:
                    button.grid_remove()
            button.update_state(enabled=shown and editable, active=shown and value == self.resolution,
                                subtitle='Original' if native else '')
        for value, button in self.rate_buttons.items():
            shown = value in self.rates
            actual = (self.rates[value] or self.file.fps) if shown else value
            if value is None:
                if shown:
                    button.grid()
                else:
                    button.grid_remove()
            button.update_state(enabled=shown and editable, active=shown and value == self.rate_key,
                                subtitle='Original' if loaded and value == self.original_rate and shown else '',
                                text=f'{rate_label(actual)} fps' if actual else 'Source cadence')
        carried = loaded and self.rate_key not in self.rate_buttons and not self.uses_rate_slider()
        if carried:
            self.carried_rate_button.grid()
            self.carried_rate_button.update_state(enabled=False, active=True,
                                                  text=self.output_fps_text(self.rates[self.rate_key]), subtitle='Custom')
        else:
            self.carried_rate_button.grid_remove()
        custom_enabled = editable and loaded and self.uses_rate_slider()
        rate_known = custom_enabled and bool(self.file.fps)
        self.rate_slider.update_state(rate_known, dragging=self.rate_drag is not None)
        self.rate_entry.configure(state='normal' if rate_known else 'disabled')
        self.source_rate_button.update_state(enabled=custom_enabled, active=custom_enabled and self.rates[None] is None)
        for value, button in self.speed_buttons.items():
            button.update_state(enabled=editable, active=value == self.performance)
        self.refresh_estimate()
        self.update_cache_status()
        self.update_folder()

    def estimate_rate(self):
        if self.rate_drag is None:
            return self.rates[self.rate_key]
        source = self.file.fps
        if self.rate_text.get() == reported_rate_label(source):
            return None
        rate = min(source, Fraction(round(self.rate_drag.value * 100), 100))
        return None if rate == source else rate

    def refresh_estimate(self):
        if not self.file:
            return
        settings = self.get_settings()
        rate = self.estimate_rate()
        previews = self.previews if self.preview_time() == self.timestamp else {}
        sample = previews.get((settings, rate))
        size = estimated_size(self.file, settings, rate, sample.bitrate if sample else None)
        if self.mode == 'pro':
            width, height = shape(self.file, settings)
            format_info = f'MP4 · {self.codec} · {width}×{height}' + (' · SDR' if self.file.hdr else '')
            self.output_info.configure(text=f'{format_info}\n{self.output_fps_text(rate)}    {size_text(size)}')
        if self.rate_drag is not None:
            self.size_readout.configure(text=size_text(sum(size)/2 if isinstance(size, tuple) else size))
            return
        if not self.size_choices:
            self.size_readout.configure(text='')
            return
        index = self.size_indices[(settings, self.rate_key)]
        self.size_position.set(index)
        amount = size if sample else self.size_choices[index][0]
        self.size_readout.configure(text=size_text(amount))

    def size_tip(self):
        if not self.size_choices:
            return 'Open a video with a known duration to choose an estimated file size.'
        largest, smallest = self.size_choices[0][0], self.size_choices[-1][0]
        scope = ('Keeps the selected resolution and frame rate while adjusting compression. ' if self.mode == 'ez'
                 else 'Uses the midpoint of each size range to pick a codec, resolution, frame rate, and quality. ')
        return (f'{size_text(largest)} to {size_text(smallest)} for one export.\n'
                f'{scope}'
                'Release to preview and update the estimate.')

    def estimate_tip(self):
        if not self.file:
            return 'Open a video to see the expected output size.'
        settings = self.get_settings()
        text = ['The range uses the configured bitrate. The estimate updates after a preview is encoded. '
                'The final size depends on the whole video.']
        if self.mode == 'pro':
            rate = self.estimate_rate()
            cq, limit = quality_parameters(self.file, settings, rate)
            text.append(f'{self.output_fps_text(rate)} · Quality target {cq} · Video limit {limit:.1f} Mbps')
        return '\n'.join(text)

    def cancel(self):
        if self.job:
            self.job.cancel()
            self.set_status('Cancelling…')
        elif self.next_action:
            self.next_action = None
            self.request_preview()
            self.set_status('Cancelled.')
            self.refresh()

    def close(self):
        self.closing = True
        if self.update_cancel is not None:
            self.update_cancel.set()
        self.next_action = None
        self.clear_preview_request()
        self.stop_original()
        self.pool.dispose()
        if self.proxy_task:
            self.proxy_task.cancel()
        if self.job:
            self.job.cancel()
        if self.update_cancel is None and not self.job and not self.workers_active():
            self.finish_close()

    def finish_close(self):
        self.render_animation.hide()
        if self.poll_timer is not None:
            self.root.after_cancel(self.poll_timer)
            self.poll_timer = None
        if self.viewer.after is not None:
            self.viewer.parent.after_cancel(self.viewer.after)
            self.viewer.after = None
        if self.preferences['remember']:
            self.persist_preferences()
        self.session.cleanup()
        self.root.destroy()


def main():
    args = sys.argv[1:]
    exe = Path(sys.executable).resolve()
    if getattr(sys, 'frozen', False) and len(args) in (3, 4):
        if args[0] == '--install-update':
            try:
                install_update(exe, Path(args[1]), int(args[2]), args[3] if len(args) == 4 else None)
            except (OSError, ValueError, UpdateError) as error:
                messagebox.showerror('Clip Compress', f'Could not install the update.\n{error}')
            return
        if args[0] == '--updated-from':
            Thread(target=clean_installed_update, args=(exe, args[1], int(args[2])), daemon=True).start()
            args = args[3:]
    root = tk.Tk()
    try:
        app = App(root)
    except tk.TclError as error:
        messagebox.showerror('Clip Compress', str(error), parent=root)
        root.destroy()
        return
    if args:
        root.after_idle(lambda: app.load(Path(args[0])))
    root.mainloop()


if __name__ == '__main__':
    main()
