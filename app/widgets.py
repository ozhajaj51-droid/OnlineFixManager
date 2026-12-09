import tkinter as tk

from . import theme


def round_rect(canvas, x1, y1, x2, y2, radius=10, **kwargs):
    points = [
        x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
        x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class RoundedButton(tk.Canvas):
    def __init__(self, master, text, command=None, width=170, height=38,
                 fill=theme.ACCENT, hover=theme.ACCENT_HOVER, fg="#ffffff",
                 radius=9, font=None, **kwargs):
        super().__init__(master, width=width, height=height, highlightthickness=0,
                         bd=0, bg=master.cget("bg"), **kwargs)
        self._command = command
        self._fill = fill
        self._hover = hover
        self._fg = fg
        self._radius = radius
        self._label = text
        self._font = font or theme.font(10, "bold")
        self._enabled = True
        self._hovering = False
        self._shape = round_rect(self, 1, 1, width - 1, height - 1, radius,
                                 fill=fill, outline="")
        self._text = self.create_text(width / 2, height / 2, text=text,
                                      fill=fg, font=self._font)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.configure(cursor="hand2")

    def _paint(self, color):
        self.itemconfigure(self._shape, fill=color)

    def _on_enter(self, _event):
        self._hovering = True
        if self._enabled:
            self._paint(self._hover)

    def _on_leave(self, _event):
        self._hovering = False
        if self._enabled:
            self._paint(self._fill)

    def _on_click(self, _event):
        if self._enabled:
            self._paint(theme.ACCENT_DARK)

    def _on_release(self, event):
        if not self._enabled:
            return
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        self._paint(self._hover if inside and self._hovering else self._fill)
        if inside and self._command:
            self._command()

    def set_text(self, text):
        self.itemconfigure(self._text, text=text)
        self._label = text

    def set_enabled(self, enabled):
        self._enabled = enabled
        self._paint(self._fill if enabled else theme.SURFACE_ALT)
        self.itemconfigure(self._text, fill=self._fg if enabled else theme.MUTED)
        self.configure(cursor="hand2" if enabled else "")


class ProgressBar(tk.Canvas):
    def __init__(self, master, height=8, **kwargs):
        super().__init__(master, height=height, highlightthickness=0, bd=0,
                         bg=master.cget("bg"), **kwargs)
        self._height = height
        self._value = 0.0
        self.bind("<Configure>", lambda _e: self._draw())

    def set(self, fraction):
        self._value = max(0.0, min(1.0, fraction or 0.0))
        self._draw()

    def _draw(self):
        self.delete("all")
        width = max(self.winfo_width(), 10)
        radius = self._height / 2
        round_rect(self, 0, 0, width, self._height, radius,
                   fill=theme.SURFACE_ALT, outline="")
        filled = int(width * self._value)
        if filled > 2:
            round_rect(self, 0, 0, max(filled, radius * 2), self._height, radius,
                       fill=theme.ACCENT, outline="")


class Card(tk.Frame):
    def __init__(self, master, **kwargs):
        super().__init__(master, bg=theme.SURFACE, highlightthickness=1,
                         highlightbackground=theme.BORDER, **kwargs)
