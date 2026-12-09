import os
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog, ttk

from . import catalog, config, covers, detect, fetcher, installer, site, theme, updater, widgets
from .version import VERSION

CARD_W = 178
CARD_H = 186
COVER_W = 160
COVER_H = 90
BIG_W = 372
BIG_H = 196
GRID_PAD = 14
PAGE_SIZE = 24


def resource_path(relative):
    """Works from the source tree and from a PyInstaller one-file build."""
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        return os.path.join(frozen_root, relative)
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), relative)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        theme.init_fonts(self)
        self.cfg = config.load()
        self.client = site.Client()
        self.cover_loader = covers.CoverLoader(size=(COVER_W, COVER_H))
        self.big_loader = covers.CoverLoader(size=(BIG_W, BIG_H), workers=3)

        self.configure(bg=theme.BG)
        self.title(f"OnlineFix Manager {VERSION}")
        self.geometry(self.cfg.get("geometry") or "1460x900")
        self.minsize(1180, 760)
        icon = resource_path("assets/icon.ico")
        if os.path.isfile(icon):
            try:
                self.iconbitmap(icon)
            except tk.TclError:
                pass
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.game_exe = ""

        self.queue = queue.Queue()
        self.games = []
        self.total = 0
        self.page = 0
        self.selected = None
        self.detail = None
        self.installs = []
        self.busy = False
        self.syncing = False
        self.category = None
        self.search_text = ""
        self._search_job = None
        self._card_items = {}
        self._cover_items = {}
        self._card_outline = {}
        self._page_cache = {}
        self._detect_cache = {}
        self._detail_for = ""
        self._toast_box = None
        self._big_cover_item = None

        self._build_styles()
        self._build_layout()
        self.after(60, self._pump)
        self.after(300, self._bootstrap)
        if self.cfg.get("check_updates", True):
            self.after(1500, self.check_updates)
        self.bind("<F5>", lambda _e: self.start_install())
        self.bind("<Prior>", lambda _e: self.turn_page(-1))
        self.bind("<Next>", lambda _e: self.turn_page(1))
        self.bind("<Control-f>", lambda _e: self.search_entry.focus_set())
        self.bind("<Escape>", lambda _e: self.search_var.set(""))

    # ------------------------------------------------------------------ styles
    def _build_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Dark.Vertical.TScrollbar", background=theme.BORDER,
                        troughcolor=theme.BG, bordercolor=theme.BG,
                        arrowcolor=theme.MUTED, darkcolor=theme.BORDER,
                        lightcolor=theme.BORDER, gripcount=0, arrowsize=0, width=9)
        style.map("Dark.Vertical.TScrollbar", background=[("active", theme.MUTED)])
        style.layout("Dark.Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        style.configure("Dark.TCombobox", fieldbackground=theme.SURFACE_ALT, background=theme.SURFACE_ALT,
                        foreground=theme.TEXT, arrowcolor=theme.MUTED, bordercolor=theme.BORDER,
                        lightcolor=theme.BORDER, darkcolor=theme.BORDER, arrowsize=14, padding=6)
        style.map("Dark.TCombobox", fieldbackground=[("readonly", theme.SURFACE_ALT)],
                  foreground=[("readonly", theme.TEXT)],
                  selectbackground=[("readonly", theme.SURFACE_ALT)],
                  selectforeground=[("readonly", theme.TEXT)])
        self.option_add("*TCombobox*Listbox.background", theme.SURFACE_ALT)
        self.option_add("*TCombobox*Listbox.foreground", theme.TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", theme.ACCENT_DARK)

    # ------------------------------------------------------------------ layout
    def _build_layout(self):
        self._build_header()

        body = tk.Frame(self, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=16, pady=(12, 8))
        body.columnconfigure(0, minsize=206)
        body.columnconfigure(1, weight=1)
        body.columnconfigure(2, minsize=418)
        body.rowconfigure(0, weight=1)

        self._build_rail(body)
        self._build_grid(body)
        self._build_detail(body)
        self._build_footer()

    def _build_header(self):
        header = tk.Frame(self, bg=theme.SURFACE, height=70)
        header.pack(fill="x")
        header.pack_propagate(False)

        logo = tk.Frame(header, bg=theme.SURFACE)
        logo.pack(side="left", padx=(20, 18))
        tk.Label(logo, text="ONLINE FIX", bg=theme.SURFACE, fg=theme.ACCENT,
                 font=theme.font(17, "bold")).pack(side="left")
        tk.Label(logo, text="MANAGER", bg=theme.SURFACE, fg=theme.TEXT,
                 font=theme.font(17, "bold")).pack(side="left", padx=(6, 0))

        self.status_chip = tk.Label(header, text="IDLE", bg=theme.SURFACE_ALT, fg=theme.MUTED,
                                    font=theme.font(9, "bold"), padx=14, pady=7)
        self.status_chip.pack(side="right", padx=(10, 20))

        self.sync_btn = widgets.RoundedButton(header, "SYNC CATALOG", self.start_sync,
                                              width=150, height=38)
        self.sync_btn.pack(side="right")
        widgets.RoundedButton(header, "SETTINGS", self.open_settings, width=104, height=38,
                              fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).pack(side="right", padx=8)
        self.update_btn = widgets.RoundedButton(header, "UPDATE", self.install_update,
                                                width=126, height=38, fill=theme.INFO,
                                                hover="#63bdf0", fg="#04202f")
        self.update_info = None

        search_wrap = tk.Frame(header, bg=theme.SURFACE_ALT, highlightthickness=1,
                               highlightbackground=theme.BORDER)
        search_wrap.pack(side="left", fill="x", expand=True, padx=(0, 14), pady=17)
        tk.Label(search_wrap, text="\u2315", bg=theme.SURFACE_ALT, fg=theme.MUTED,
                 font=theme.font(13)).pack(side="left", padx=(12, 4))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", self._on_search_change)
        self.search_entry = tk.Entry(search_wrap, textvariable=self.search_var, bg=theme.SURFACE_ALT,
                                     fg=theme.TEXT, insertbackground=theme.ACCENT, relief="flat",
                                     font=theme.font(11), highlightthickness=0, bd=0)
        self.search_entry.pack(side="left", fill="both", expand=True, padx=(0, 12), pady=6)
        self.search_entry.bind("<Escape>", lambda _e: self.search_var.set(""))
        self.search_placeholder = tk.Label(search_wrap, text="search the whole catalog — instant, offline",
                                           bg=theme.SURFACE_ALT, fg=theme.MUTED, font=theme.font(11))
        self.search_placeholder.place(x=34, rely=0.5, anchor="w")
        self.search_placeholder.bind("<Button-1>", lambda _e: self.search_entry.focus_set())

    def _build_rail(self, parent):
        rail = tk.Frame(parent, bg=theme.SURFACE, width=204)
        rail.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        rail.grid_propagate(False)

        tk.Label(rail, text="LIBRARY", bg=theme.SURFACE, fg=theme.MUTED,
                 font=theme.font(8, "bold")).pack(anchor="w", padx=16, pady=(16, 8))
        self.rail_frame = tk.Frame(rail, bg=theme.SURFACE)
        self.rail_frame.pack(fill="both", expand=True, padx=8)

        tk.Label(rail, text="catalog: freetp.org", bg=theme.SURFACE, fg=theme.MUTED,
                 font=theme.font(8)).pack(anchor="w", padx=16, pady=(8, 14))

    def _build_grid(self, parent):
        wrap = tk.Frame(parent, bg=theme.BG)
        wrap.grid(row=0, column=1, sticky="nsew")
        wrap.rowconfigure(1, weight=1)
        wrap.columnconfigure(0, weight=1)

        toolbar = tk.Frame(wrap, bg=theme.BG)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.count_label = tk.Label(toolbar, text="", bg=theme.BG, fg=theme.TEXT,
                                    font=theme.font(11, "bold"))
        self.count_label.pack(side="left")
        self.page_label = tk.Label(toolbar, text="", bg=theme.BG, fg=theme.MUTED,
                                   font=theme.font(9))
        self.page_label.pack(side="left", padx=10)
        self.next_btn = widgets.RoundedButton(toolbar, "NEXT  \u203a", lambda: self.turn_page(1),
                                              width=88, height=28, fill=theme.SURFACE_ALT,
                                              hover=theme.BORDER, fg=theme.TEXT,
                                              font=theme.font(9, "bold"))
        self.next_btn.pack(side="right")
        self.prev_btn = widgets.RoundedButton(toolbar, "\u2039  PREV", lambda: self.turn_page(-1),
                                              width=88, height=28, fill=theme.SURFACE_ALT,
                                              hover=theme.BORDER, fg=theme.TEXT,
                                              font=theme.font(9, "bold"))
        self.prev_btn.pack(side="right", padx=(0, 6))

        holder = tk.Frame(wrap, bg=theme.BG)
        holder.grid(row=1, column=0, sticky="nsew")
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(holder, bg=theme.BG, highlightthickness=0, bd=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.canvas.yview,
                               style="Dark.Vertical.TScrollbar")
        scroll.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=scroll.set)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", lambda e: self.canvas.yview_scroll(-2, "units"))
        self.canvas.bind("<Button-5>", lambda e: self.canvas.yview_scroll(2, "units"))
        self.canvas.bind("<Configure>", lambda _e: self._render_grid())

    def _build_detail(self, parent):
        panel = tk.Frame(parent, bg=theme.SURFACE)
        panel.grid(row=0, column=2, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(3, weight=1)

        cover_holder = tk.Frame(panel, bg=theme.SURFACE)
        cover_holder.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 0))
        self.big_cover = tk.Canvas(cover_holder, height=BIG_H, bg=theme.SURFACE_ALT,
                                   highlightthickness=0, bd=0)
        self.big_cover.pack(fill="x")
        self.big_cover.bind("<Configure>", lambda _e: self._draw_big_cover(self.selected))

        info = tk.Frame(panel, bg=theme.SURFACE)
        info.grid(row=1, column=0, sticky="ew", padx=16, pady=(12, 0))
        info.columnconfigure(0, weight=1)
        self.game_title = tk.Label(info, text="Pick a game", bg=theme.SURFACE, fg=theme.TEXT,
                                   font=theme.font(15, "bold"), anchor="w", justify="left",
                                   wraplength=380)
        self.game_title.grid(row=0, column=0, sticky="w")
        self.game_meta = tk.Label(info, text="the whole freetp.org catalog, offline and instant",
                                  bg=theme.SURFACE, fg=theme.MUTED, font=theme.font(9),
                                  anchor="w", justify="left", wraplength=380)
        self.game_meta.grid(row=1, column=0, sticky="w", pady=(4, 0))

        controls = tk.Frame(panel, bg=theme.SURFACE)
        controls.grid(row=2, column=0, sticky="ew", padx=16, pady=(12, 0))
        controls.columnconfigure(0, weight=1)
        tk.Label(controls, text="GAME FOLDER", bg=theme.SURFACE, fg=theme.MUTED,
                 font=theme.font(8, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
        self.path_var = tk.StringVar(value=self.cfg.get("last_install_dir", ""))
        self.path_combo = ttk.Combobox(controls, textvariable=self.path_var, style="Dark.TCombobox",
                                       font=theme.font(9))
        self.path_combo.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(5, 0), ipady=3)
        self.path_combo.bind("<<ComboboxSelected>>", self._on_path_pick)
        widgets.RoundedButton(controls, "RESCAN", self.rescan_installs, width=86, height=30,
                              fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).grid(row=1, column=2, padx=(6, 0), pady=(5, 0))
        self.detect_label = tk.Label(controls, text="no game selected", bg=theme.SURFACE,
                                     fg=theme.MUTED, font=theme.font(8), anchor="w")
        self.detect_label.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        widgets.RoundedButton(controls, "BROWSE", self.browse_dir, width=86, height=28,
                              fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).grid(row=2, column=2, padx=(6, 0), pady=(4, 0))

        actions = tk.Frame(panel, bg=theme.SURFACE)
        actions.grid(row=3, column=0, sticky="new", padx=16, pady=(12, 0))
        self.install_btn = widgets.RoundedButton(actions, "DOWNLOAD + INSTALL", self.start_install,
                                                 width=196, height=40)
        self.install_btn.pack(side="left")
        widgets.RoundedButton(actions, "PAGE", self.open_page, width=74, height=40,
                              fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).pack(side="left", padx=6)
        widgets.RoundedButton(actions, "LOCAL", self.pick_local, width=80, height=40,
                              fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).pack(side="left")
        self.play_btn = widgets.RoundedButton(actions, "▶ PLAY", self.play_game,
                                              width=88, height=40, fill=theme.ACCENT_DARK,
                                              hover=theme.ACCENT, fg=theme.TEXT)

        self.mirror_holder = tk.Frame(panel, bg=theme.SURFACE)
        self.mirror_holder.grid(row=4, column=0, sticky="ew", padx=16, pady=(10, 0))

        tk.Label(panel, text="ACTIVITY", bg=theme.SURFACE, fg=theme.MUTED,
                 font=theme.font(8, "bold")).grid(row=5, column=0, sticky="w", padx=16, pady=(10, 4))

        log_frame = tk.Frame(panel, bg=theme.SURFACE)
        log_frame.grid(row=6, column=0, sticky="nsew", padx=16, pady=(0, 16))
        panel.rowconfigure(6, weight=1)
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log_text = tk.Text(log_frame, bg=theme.BG, fg=theme.TEXT, relief="flat",
                                font=("Consolas", 9), wrap="word", height=7, width=30,
                                highlightthickness=1, highlightbackground=theme.BORDER,
                                insertbackground=theme.TEXT, padx=9, pady=7)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        self.log_text.configure(state="disabled")
        self.log_text.tag_configure("ok", foreground=theme.ACCENT)
        self.log_text.tag_configure("warn", foreground=theme.WARNING)
        self.log_text.tag_configure("err", foreground=theme.DANGER)
        self.log_text.bind("<MouseWheel>",
                           lambda e: self.log_text.yview_scroll(-1 * (e.delta // 120), "units"))

    def _build_footer(self):
        footer = tk.Frame(self, bg=theme.SURFACE, height=34)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        self.footer_label = tk.Label(footer, text="catalog not indexed", bg=theme.SURFACE,
                                     fg=theme.MUTED, font=theme.font(8))
        self.footer_label.pack(side="left", padx=18)
        self.stage_label = tk.Label(footer, text="", bg=theme.SURFACE, fg=theme.MUTED,
                                    font=theme.font(8))
        self.stage_label.pack(side="left", padx=(10, 0))
        self.progress_label = tk.Label(footer, text="", bg=theme.SURFACE, fg=theme.MUTED,
                                       font=theme.font(8, "bold"), width=5, anchor="e")
        self.progress_label.pack(side="right", padx=(8, 18))
        self.progress = widgets.ProgressBar(footer, height=6)
        self.progress.pack(side="right", fill="x", expand=True, padx=(0, 0))

    # ------------------------------------------------------------------ data
    def _bootstrap(self):
        total, last = catalog.stats()
        self._refresh_rail()
        if total == 0:
            self.start_sync(quick=False)
        else:
            self._update_footer(total, last)
            self._refresh()

    def _update_footer(self, total, last_seen):
        when = time.strftime("%d.%m %H:%M", time.localtime(last_seen)) if last_seen else "never"
        self.footer_label.configure(text=f"{total:,} games indexed  |  last sync {when}")

    def start_sync(self, quick=True):
        if self.syncing:
            return
        self.syncing = True
        self._sync_quick = quick
        self.sync_btn.set_enabled(False)
        self._set_status("SYNCING", theme.WARNING)
        self.progress.set(0.0)
        threading.Thread(target=self._sync_worker, daemon=True).start()

    def _sync_worker(self):
        try:
            cat = catalog.Catalog()
            cat.sync(on_log=self.log,
                     on_progress=lambda done, total: self.queue.put(
                         ("sync_progress", done, total)),
                     quick=getattr(self, "_sync_quick", True))
            self.queue.put(("synced",))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("error", f"catalog sync failed: {exc}"))
        finally:
            self.syncing = False

    def _refresh_rail(self):
        for child in self.rail_frame.winfo_children():
            child.destroy()
        cats = catalog.categories()
        cats.sort(key=lambda item: (item[0] != "po-seti", -item[1], item[0]))
        rows = [("All games", None, sum(n for _c, n in cats))]
        rows += [(catalog.category_title(slug), slug, n) for slug, n in cats]
        for label, slug, count in rows:
            self._rail_row(label, slug, count)

    def _rail_row(self, label, slug, count):
        active = self.category == slug
        row = tk.Frame(self.rail_frame, bg=theme.SURFACE_ALT if active else theme.SURFACE,
                       cursor="hand2")
        row.pack(fill="x", pady=1)
        bar = tk.Frame(row, bg=theme.ACCENT if active else row["bg"], width=3)
        bar.pack(side="left", fill="y")
        short = label if len(label) <= 20 else label[:19].rstrip() + "…"
        name = tk.Label(row, text=short, bg=row["bg"], fg=theme.TEXT if active else theme.MUTED,
                        font=theme.font(9, "bold" if active else "normal"), anchor="w")
        name.pack(side="left", fill="x", expand=True, padx=(9, 4), pady=6)
        num = tk.Label(row, text=f"{count:,}", bg=row["bg"], fg=theme.MUTED, font=theme.font(8))
        num.pack(side="right", padx=(0, 10))
        for widget in (row, name, num):
            widget.bind("<Button-1>", lambda _e, s=slug: self.select_category(s))
        name.bind("<Enter>", lambda _e, n=name: n.configure(fg=theme.TEXT))
        name.bind("<Leave>", lambda _e, n=name, a=active: n.configure(fg=theme.TEXT if a else theme.MUTED))

    def select_category(self, slug):
        self.category = slug
        self.page = 0
        self._refresh_rail()
        self._refresh()

    def _on_search_change(self, *_args):
        if self.search_var.get():
            self.search_placeholder.place_forget()
        else:
            self.search_placeholder.place(x=34, rely=0.5, anchor="w")
        if self._search_job:
            self.after_cancel(self._search_job)
        self._search_job = self.after(120, self._apply_search)

    def _apply_search(self):
        self._search_job = None
        self.search_text = self.search_var.get().strip()
        self.page = 0
        self._refresh()

    def _refresh(self):
        self.total = catalog.count_games(self.search_text, self.category)
        pages = max(1, (self.total + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = min(self.page, pages - 1)
        self.games = catalog.page_games(self.search_text, self.category,
                                        limit=PAGE_SIZE, offset=self.page * PAGE_SIZE)
        scope = catalog.category_title(self.category) if self.category else "all games"
        self.count_label.configure(text=f"{self.total:,} games")
        self.page_label.configure(text=f"{scope.lower()}  |  page {self.page + 1} of {pages}")
        self._render_grid()

    def turn_page(self, delta):
        pages = max(1, (self.total + PAGE_SIZE - 1) // PAGE_SIZE)
        new_page = min(max(0, self.page + delta), pages - 1)
        if new_page == self.page:
            return
        self.page = new_page
        self.games = catalog.page_games(self.search_text, self.category,
                                        limit=PAGE_SIZE, offset=self.page * PAGE_SIZE)
        self._render_grid()
        self.canvas.yview_moveto(0)

    # ------------------------------------------------------------------ grid
    def _render_grid(self):
        self.canvas.delete("all")
        self._card_items.clear()
        self._cover_items.clear()
        self._card_outline.clear()
        width = max(self.canvas.winfo_width(), CARD_W + GRID_PAD * 2)
        cols = max(1, (width - GRID_PAD) // (CARD_W + GRID_PAD))
        left = GRID_PAD + max(0, (width - cols * (CARD_W + GRID_PAD)) // 2)

        if not self.games:
            self.canvas.create_text(width // 2, 120, text="nothing here yet", fill=theme.MUTED,
                                    font=theme.font(12, "bold"))
            self.canvas.create_text(width // 2, 148, text="hit SYNC CATALOG to pull the site",
                                    fill=theme.MUTED, font=theme.font(9))
            self.canvas.configure(scrollregion=(0, 0, width, 300))
            return

        for index, game in enumerate(self.games):
            row, col = divmod(index, cols)
            x = left + col * (CARD_W + GRID_PAD)
            y = GRID_PAD + row * (CARD_H + GRID_PAD)
            self._draw_card(x, y, game)

        rows = (len(self.games) + cols - 1) // cols
        self.canvas.configure(scrollregion=(0, 0, width, GRID_PAD + rows * (CARD_H + GRID_PAD)))

    def _draw_card(self, x, y, game):
        selected = self.selected and self.selected["id"] == game["id"]
        tag = f"game{game['id']}"
        shape = widgets.round_rect(self.canvas, x, y, x + CARD_W, y + CARD_H, 10,
                                   fill=theme.SURFACE,
                                   outline=theme.ACCENT if selected else theme.BORDER,
                                   width=2 if selected else 1, tags=(tag,))
        img_x = x + (CARD_W - COVER_W) // 2
        img_y = y + 9
        widgets.round_rect(self.canvas, img_x, img_y, img_x + COVER_W, img_y + COVER_H, 6,
                           fill=theme.SURFACE_ALT, outline="", tags=(tag,))

        photo = self.cover_loader.request(game["thumb"])
        image_id = self.canvas.create_image(img_x, img_y, anchor="nw", tags=(tag,))
        self._cover_items[game["id"]] = (image_id, game["thumb"], img_x, img_y)
        if photo:
            self.canvas.itemconfigure(image_id, image=photo)
            if image_id not in self._card_items.setdefault("photos", []):
                self._card_items.setdefault("photos", []).append(image_id)

        title = game["name"]
        if len(title) > 46:
            title = title[:44].rstrip() + "\u2026"
        self.canvas.create_text(x + 10, y + 9 + COVER_H + 10, text=title, fill=theme.TEXT,
                                font=theme.font(9, "bold"), width=CARD_W - 20, anchor="nw",
                                tags=(tag,))
        chip = self._card_chip(game)
        chip_item = self.canvas.create_text(x + 10, y + CARD_H - 22, text=chip,
                                            fill=theme.ACCENT if selected else theme.MUTED,
                                            font=theme.font(7, "bold"), anchor="nw", tags=(tag,))
        self._card_outline[game["id"]] = (shape, chip_item)
        self.canvas.tag_bind(tag, "<Button-1>", lambda _e, g=game: self.select_game(g))
        self.canvas.tag_bind(tag, "<Double-Button-1>",
                             lambda _e, g=game: self._quick_install(g))
        self.canvas.tag_bind(tag, "<Enter>", lambda _e, g=game: self._hover_card(g, True))
        self.canvas.tag_bind(tag, "<Leave>", lambda _e, g=game: self._hover_card(g, False))

    GENRE_MAP = {
        "\u044d\u043a\u0448\u0435\u043d\u044b": "ACTION", "\u044d\u043a\u0448\u0435\u043d": "ACTION",
        "\u0438\u043d\u0434\u0438": "INDIE", "\u043f\u0440\u0438\u043a\u043b\u044e\u0447\u0435\u043d\u0438\u044f": "ADVENTURE",
        "\u043a\u0430\u0437\u0443\u0430\u043b\u044c\u043d\u044b\u0435": "CASUAL",
        "\u0441\u043f\u043e\u0440\u0442\u0438\u0432\u043d\u044b\u0435": "SPORT",
        "\u0433\u043e\u043d\u043a\u0438": "RACING", "\u0441\u0442\u0440\u0430\u0442\u0435\u0433\u0438\u0438": "STRATEGY",
        "\u0448\u0443\u0442\u0435\u0440\u044b": "SHOOTER", "\u0441\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440\u044b": "SIMULATION",
        "\u0441\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440": "SIMULATION",
        "\u0440\u043f\u0433": "RPG", "\u0440\u043e\u043b\u0435\u0432\u044b\u0435": "RPG",
        "\u0443\u0436\u0430\u0441\u044b": "HORROR", "\u0445\u043e\u0440\u0440\u043e\u0440": "HORROR",
        "\u0433\u043e\u043b\u043e\u0432\u043e\u043b\u043e\u043c\u043a\u0438": "PUZZLE",
        "\u0430\u0440\u043a\u0430\u0434\u044b": "ARCADE", "\u0430\u0440\u043a\u0430\u0434\u0430": "ARCADE",
        "\u0432\u044b\u0436\u0438\u0432\u0430\u043d\u0438\u0435": "SURVIVAL",
        "\u043f\u0435\u0441\u043e\u0447\u043d\u0438\u0446\u0430": "SANDBOX",
        "\u0441\u0442\u0435\u043b\u0441": "STEALTH", "\u043f\u043b\u0430\u0442\u0444\u043e\u0440\u043c\u0435\u0440": "PLATFORMER",
        "\u0440\u0438\u0442\u043c": "RHYTHM", "\u0444\u0430\u0439\u0442\u0438\u043d\u0433": "FIGHTING",
    }

    @classmethod
    def _localize_genre(cls, tag):
        low = tag.lower()
        for key, label in cls.GENRE_MAP.items():
            if key in low:
                return label
        if "(" in tag and ")" in tag:
            inner = tag[tag.find("(") + 1:tag.rfind(")")].strip()
            if inner and not any("\u0400" <= ch <= "\u04FF" for ch in inner):
                return inner.upper()[:22]
        if any("\u0400" <= ch <= "\u04FF" for ch in tag):
            return "GAME"
        return tag.upper()[:22]

    @classmethod
    def _card_chip(cls, game):
        tags = [t.strip() for t in (game.get("tags") or "").split(",") if t.strip()]
        for tag in tags:
            low = tag.lower()
            if any(skip in low for skip in ("\u0438\u0433\u0440\u0430 \u043f\u043e \u0441\u0435\u0442\u0438",
                                            "\u0441\u0435\u0442\u0435\u0432\u043e\u0439", "steam",
                                            "multiplayer", "lan", "\u0440\u0443\u0441\u0441\u043a")):
                continue
            return cls._localize_genre(tag)
        return catalog.category_title(game.get("category") or "")

    def _hover_card(self, game, inside):
        self.canvas.configure(cursor="hand2" if inside else "")
        entry = self._card_outline.get(game["id"])
        if not entry or (self.selected and self.selected["id"] == game["id"]):
            return
        self.canvas.itemconfigure(entry[0],
                                  outline=theme.ACCENT_HOVER if inside else theme.BORDER)

    def _highlight_selection(self):
        for game_id, (shape, chip) in self._card_outline.items():
            active = bool(self.selected and self.selected["id"] == game_id)
            self.canvas.itemconfigure(shape, outline=theme.ACCENT if active else theme.BORDER,
                                      width=2 if active else 1)
            self.canvas.itemconfigure(chip, fill=theme.ACCENT if active else theme.MUTED)

    def _on_wheel(self, event):
        self.canvas.yview_scroll(-1 * (event.delta // 120), "units")

    def _quick_install(self, game):
        self.select_game(game)
        self.after(120, self.start_install)

    def select_game(self, game):
        self.selected = game
        self._highlight_selection()
        self.game_title.configure(text=game["name"])
        tags = game.get("tags") or ""
        self.game_meta.configure(text=tags[:120] if tags else game["url"])
        self._draw_big_cover(game)
        cached = self._page_cache.get(game["url"])
        if cached:
            self.detail = cached
            self._detail_for = game["url"]
            self._show_mirrors(cached)
        else:
            self.detail = None
            self._detail_for = ""
            self._clear_mirrors()
            threading.Thread(target=self._detail_worker, args=(game,), daemon=True).start()
        if game["name"] in self._detect_cache:
            self._show_installs(self._detect_cache[game["name"]], game["name"])
        else:
            threading.Thread(target=self._detect_worker, args=(game["name"],), daemon=True).start()

    def _draw_big_cover(self, game):
        self.big_cover.delete("all")
        width = max(self.big_cover.winfo_width(), 360)
        self.big_cover.create_rectangle(0, 0, width, BIG_H, fill=theme.SURFACE_ALT, outline="")
        if not game:
            self.big_cover.create_text(width // 2, BIG_H // 2,
                                       text="SELECT A GAME FROM THE GRID", fill=theme.MUTED,
                                       font=theme.font(9, "bold"))
            return
        photo = self.big_loader.request(game.get("thumb", ""))
        self._big_cover_item = None
        if photo:
            self._big_cover_item = self.big_cover.create_image(width // 2, BIG_H // 2, image=photo)
        else:
            self.big_cover.create_text(width // 2, BIG_H // 2, text=game["name"][:46],
                                       fill=theme.MUTED, font=theme.font(11, "bold"),
                                       width=width - 50, justify="center")

    # ------------------------------------------------------------------ detail
    def _detail_worker(self, game):
        try:
            page = self._page_cache.get(game["url"]) or self.client.article(game["url"])
            self._page_cache[game["url"]] = page
            if self.selected and self.selected["url"] == game["url"]:
                self.detail = page
                self._detail_for = game["url"]
            self.queue.put(("detail", page, game["url"]))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("detail_failed", str(exc), game["url"]))

    def _detect_worker(self, name):
        try:
            installs = detect.find_installs(name)
            self.queue.put(("installs", installs, name))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("error", f"detection failed: {exc}"))

    def _clear_mirrors(self):
        for child in self.mirror_holder.winfo_children():
            child.destroy()
        tk.Label(self.mirror_holder, text="loading mirrors\u2026", bg=theme.SURFACE,
                 fg=theme.MUTED, font=theme.font(8)).pack(anchor="w")

    def _show_mirrors(self, page):
        for child in self.mirror_holder.winfo_children():
            child.destroy()
        if not page.candidates:
            tk.Label(self.mirror_holder, text="no mirrors parsed on the page", bg=theme.SURFACE,
                     fg=theme.WARNING, font=theme.font(8)).pack(anchor="w")
            return
        tk.Label(self.mirror_holder, text=f"MIRRORS ({len(page.candidates)})", bg=theme.SURFACE,
                 fg=theme.MUTED, font=theme.font(8, "bold")).pack(anchor="w")
        row = tk.Frame(self.mirror_holder, bg=theme.SURFACE)
        row.pack(fill="x", pady=(6, 0))
        for index, candidate in enumerate(page.candidates[:4]):
            label = f"{index + 1} \u00b7 {candidate.kind.upper()}"
            widgets.RoundedButton(row, label, lambda url=candidate.url: self._copy_link(url),
                                  width=96, height=28, fill=theme.SURFACE_ALT,
                                  hover=theme.BORDER, fg=theme.TEXT,
                                  font=theme.font(8, "bold")).pack(side="left", padx=(0, 6))

    def _show_installs(self, installs, name=None):
        self.installs = installs
        if name:
            self._detect_cache[name] = installs
        self.path_combo.configure(values=[f"{i.name}  \u2192  {i.path}" for i in installs])
        if installs:
            best = installs[0]
            self.path_var.set(f"{best.name}  \u2192  {best.path}")
            self.detect_label.configure(
                text=f"detected via {best.source} \u00b7 match {int(best.score * 100)}%",
                fg=theme.ACCENT)
        else:
            self.detect_label.configure(text="not installed here \u2014 browse to the folder",
                                        fg=theme.WARNING)

    def _on_path_pick(self, _event):
        value = self.path_var.get()
        if "  \u2192  " in value:
            self.path_var.set(value.split("  \u2192  ", 1)[1])
        self.cfg["last_install_dir"] = self.path_var.get()
        config.save(self.cfg)

    def current_install_dir(self):
        value = self.path_var.get().strip()
        if "  \u2192  " in value:
            value = value.split("  \u2192  ", 1)[1]
        return value if os.path.isdir(value) else ""

    def rescan_installs(self):
        if self.selected:
            self._detect_cache.pop(self.selected["name"], None)
            self.detect_label.configure(text="scanning\u2026", fg=theme.MUTED)
            threading.Thread(target=self._detect_worker, args=(self.selected["name"],),
                             daemon=True).start()

    def browse_dir(self):
        chosen = filedialog.askdirectory(title="Select the game folder")
        if chosen:
            self.path_var.set(chosen)
            self.cfg["last_install_dir"] = chosen
            config.save(self.cfg)
            self.detect_label.configure(text="manual path", fg=theme.MUTED)

    def open_page(self):
        if self.selected:
            webbrowser.open(self.selected["url"])

    def pick_local(self):
        path = filedialog.askopenfilename(
            title="Pick a downloaded online-fix archive",
            filetypes=[("Archives", "*.zip *.rar *.7z *.exe"), ("All files", "*.*")])
        if not path:
            return
        self.log(f"local file: {path}", "ok")
        self.progress.set(0.05)
        self._set_busy(True)
        threading.Thread(target=self._install_worker,
                         args=(path, self.selected["name"] if self.selected else ""),
                         daemon=True).start()

    # ------------------------------------------------------------------ install
    def start_install(self):
        if self.busy:
            return
        if not self.selected:
            self._toast("pick a game from the grid first", "warn")
            return
        self._set_busy(True)
        self.progress.set(0.02)
        threading.Thread(target=self._resolve_worker, daemon=True).start()

    def _resolve_worker(self):
        try:
            page = (self.detail if self._detail_for == self.selected["url"] else None) \
                or self._page_cache.get(self.selected["url"]) \
                or self.client.article(self.selected["url"])
            self._page_cache[self.selected["url"]] = page
            chosen = None
            gated = []
            fixes = []
            for candidate in page.candidates:
                if candidate.kind != "host":
                    gated.append(candidate)   # getfile mirrors are captcha-gated by design
                    continue
                try:
                    final, ctype, length = self.client.probe(candidate.url)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"mirror skipped: {exc}", "warn")
                    gated.append(candidate)
                    continue
                if final and ("zip" in ctype or "rar" in ctype or "7z" in ctype
                              or "octet-stream" in ctype or "msdownload" in ctype):
                    chosen = (candidate, final, length)
                    break
                gated.append(candidate)

            gate_url = ""
            if not chosen:
                self.log("picking the online-fix package, not the repack torrent")
                for candidate in gated:
                    if candidate.kind != "getfile":
                        continue
                    info = self.client.mirror_file_info(candidate.url)
                    name = (info.get("name") or "").lower()
                    ftype = (info.get("type") or "").lower()
                    if "torrent" in ftype or name.endswith(".torrent"):
                        self.log(f"skipped repack mirror: {info.get('name') or candidate.url}")
                        continue
                    self.log(f"fix mirror: {info.get('name')} "
                             f"({info.get('size_text') or '?'})", "ok")
                    fixes.append((info.get("size") or 10 ** 12, candidate, info))
                fixes.sort(key=lambda item: item[0])
                if fixes:
                    gate_url = fixes[0][1].url
                elif gated:
                    self.log("no separate fix on this page - falling back to the repack", "warn")
                    gate_url = gated[0].url

            if chosen:
                candidate, final, length = chosen
                self.log(f"mirror: {candidate.label} ({installer.human_size(length)})", "ok")
                path = installer.download(
                    final, self.cfg["download_dir"],
                    on_progress=lambda done, total: self.queue.put(
                        ("progress", (done / total) if total else 0.0,
                         f"{installer.human_size(done)} / "
                         f"{installer.human_size(total) if total else '?'}")),
                    on_log=self.log, referer=page.url)
                self._install_worker(path, page.name)
                return

            if not gate_url:
                gate_url = page.url
            self.queue.put(("progress", 0.05, "clearing the site gate"))
            try:
                local = fetcher.fetch_gated(
                    gate_url, self.cfg["download_dir"],
                    on_log=self.log,
                    on_progress=lambda done, total: self.queue.put(
                        ("progress", 0.3 if not total else min(0.35, done / total * 0.35),
                         f"gateway download  {installer.human_size(done)}")))
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"the site gate refused the download ({exc}). "
                    "Use LOCAL with a package you already saved.") from exc
            self._install_worker(local, page.name)
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("error", str(exc)))
            self.queue.put(("busy", False))

    def _watch_downloads(self, timeout=180):
        watch_dirs = [self.cfg["download_dir"], os.path.join(os.path.expanduser("~"), "Downloads")]
        known = set()
        for folder in watch_dirs:
            if os.path.isdir(folder):
                for entry in os.scandir(folder):
                    known.add(os.path.normcase(entry.path))
        started = time.time()

        def loop():
            while time.time() - started < timeout:
                for folder in watch_dirs:
                    if not os.path.isdir(folder):
                        continue
                    for entry in os.scandir(folder):
                        if not entry.is_file() or not entry.name.lower().endswith(
                                (".zip", ".rar", ".7z", ".exe")):
                            continue
                        if os.path.normcase(entry.path) in known:
                            continue
                        if time.time() - entry.stat().st_mtime < 5:
                            continue
                        time.sleep(1.5)
                        self.log(f"picked up browser download: {entry.name}", "ok")
                        self._install_worker(entry.path,
                                             self.selected["name"] if self.selected else "")
                        return
                time.sleep(3)
            self.log("no archive showed up in Downloads", "warn")
            self.queue.put(("busy", False))

        threading.Thread(target=loop, daemon=True).start()

    def _install_worker(self, archive_path, game_name):
        try:
            work = os.path.join(config.WORK_DIR, str(time.time_ns()))
            os.makedirs(work, exist_ok=True)
            is_torrent = archive_path.lower().endswith(".torrent")
            is_fix_exe = (archive_path.lower().endswith(".exe")
                          and installer.detect_setup_type(archive_path) != "unknown")
            if is_fix_exe:
                self.log(f"fix installer: {os.path.basename(archive_path)} "
                         f"[{installer.detect_setup_type(archive_path)}]")
                package = os.path.dirname(archive_path)
            elif is_torrent:
                self.queue.put(("progress", 0.05, "torrent: looking for peers"))
                installer.download_torrent(
                    archive_path, work, on_log=self.log,
                    on_progress=lambda done, total: self.queue.put(
                        ("progress", max(0.05, done * 0.45),
                         f"torrent {int(done * 100)}%")))
                package = installer.package_root(work)
            else:
                self.queue.put(("progress", 0.12, "unpacking package"))
                installer.extract(archive_path, work, on_log=self.log)
                package = work

            game_dir = self.current_install_dir()
            if not game_dir and game_name:
                found = detect.find_installs(game_name)
                if found:
                    game_dir = found[0].path
                    self.log(f"auto-detected install: {game_dir}", "ok")
            if not game_dir and game_name:
                self.queue.put(("progress", 0.4, "scanning disks for the game"))
                self.log("library scan came up empty, walking the drives", "warn")
                found = detect.deep_find(game_name)
                if found:
                    game_dir = found[0].path
                    self.log(f"found on disk: {game_dir} ({int(found[0].score * 100)}%)", "ok")
                    self.cfg["last_install_dir"] = game_dir
                    config.save(self.cfg)
                    self.queue.put(("installs", found))
            if not game_dir:
                if not is_torrent:
                    raise RuntimeError(
                        "the game is not on this machine yet. Install it once, or pick its "
                        "folder with BROWSE, then press INSTALL again.")
                safe = "".join(ch for ch in (game_name or "game") if ch not in '\\/:*?"<>|')
                game_dir = os.path.join(config.APP_DIR, "games", safe.strip() or "game")
                os.makedirs(game_dir, exist_ok=True)
                self.log(f"no installed copy found - building the game in {game_dir}", "ok")
                self.queue.put(("path", game_dir))
                self.cfg["last_install_dir"] = game_dir
                config.save(self.cfg)

            setup = archive_path if is_fix_exe else installer.find_setup(package)
            if setup and (is_torrent or is_fix_exe):
                self.log("repack installer found - it unpacks straight into the game folder")
                copied = 0
            else:
                self.queue.put(("progress", 0.55, "copying files into the game folder"))
                copied = installer.copy_tree(package, game_dir, on_log=self.log,
                                             skip_paths=[setup] if setup else [])

            self.queue.put(("progress", 0.75, "installing quietly"))
            if setup and self.cfg.get("ghost_install", True):
                info = installer.ghost_install(setup, game_dir, on_log=self.log,
                                               workdir=package, payload_copied=copied,
                                               timeout=3600 if is_torrent else 600)
                self.log(f"install mode: {info['mode']} ({info['kind']})",
                         "ok" if info["ran"] or copied else "warn")
            elif setup:
                self.log("ghost install disabled - package files were copied", "warn")
            self.queue.put(("progress", 1.0, "installed"))
            self.queue.put(("status", "READY", theme.ACCENT))
            exe = installer.find_game_exe(game_dir, game_name or "")
            if exe:
                self.queue.put(("game_exe", exe))
                if self.cfg.get("auto_launch", True):
                    self.queue.put(("progress", 1.0, "starting the game"))
                    time.sleep(1.5)
                    installer.launch_exe(exe, on_log=self.log)
                    self.log("game started - that was the whole install", "ok")
                else:
                    self.log("installation finished - press PLAY when you want it", "ok")
            else:
                self.log("no game executable spotted - point BROWSE at the folder", "warn")
                self.log("installation finished - nothing else to click", "ok")
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("error", str(exc)))
        finally:
            self.queue.put(("busy", False))

    # ------------------------------------------------------------------ plumbing
    def log(self, message, tag=""):
        self.queue.put(("log", message, tag))

    def _append_log(self, message, tag=""):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp[11:]}] {message}\n", tag)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        try:
            with open(config.LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] {message}\n")
        except OSError:
            pass

    def _toast(self, message, kind="info"):
        """A quiet corner note instead of a modal box - nothing blocks the bench."""
        palette = {"info": (theme.SURFACE_ALT, theme.TEXT),
                   "ok": (theme.ACCENT_DARK, "#eaffdf"),
                   "warn": ("#463618", theme.WARNING),
                   "err": ("#451f1f", "#ffd9d9")}
        background, foreground = palette.get(kind, palette["info"])
        if self._toast_box is not None:
            try:
                self._toast_box.destroy()
            except tk.TclError:
                pass
        box = tk.Frame(self, bg=background, highlightthickness=1,
                       highlightbackground=theme.BORDER)
        tk.Frame(box, bg=foreground, width=3).pack(side="left", fill="y")
        tk.Label(box, text=message, bg=background, fg=foreground, font=theme.font(9),
                 wraplength=430, justify="left", padx=12, pady=9).pack(side="left")
        box.place(relx=1.0, rely=1.0, x=-24, y=-52, anchor="se")
        self._toast_box = box
        self.after(5200, lambda b=box: self._drop_toast(b))

    def _drop_toast(self, box):
        try:
            box.destroy()
        except tk.TclError:
            pass
        if self._toast_box is box:
            self._toast_box = None

    def _copy_link(self, url):
        self.clipboard_clear()
        self.clipboard_append(url)
        self._toast("mirror link copied to the clipboard", "ok")

    def _set_status(self, text, color):
        self.status_chip.configure(text=text, fg=color)

    def _set_busy(self, busy):
        self.busy = busy
        self.install_btn.set_enabled(not busy)
        self.install_btn.set_text("WORKING\u2026" if busy else "DOWNLOAD + INSTALL")
        self._set_status("WORKING" if busy else "IDLE",
                         theme.WARNING if busy else theme.MUTED)
        if not busy:
            self.after(1400, lambda: None if self.busy
                       else self.stage_label.configure(text=""))

    def _on_update_available(self, info):
        self.update_info = info
        self.update_btn.set_text(f"UPDATE {info['version']}")
        self.update_btn.pack(side="right", padx=8, before=self.sync_btn)
        self.log(f"update available: {VERSION} -> {info['version']}", "ok")
        if self.cfg.get("auto_install_updates", True):
            self.log("downloading the new build automatically")
            self.install_update()

    def _apply_update(self, path):
        self.log(f"update downloaded: {os.path.basename(path)}", "ok")
        try:
            restarted = updater.apply_and_restart(path)
        except Exception as exc:  # noqa: BLE001
            restarted = False
            self.log(f"could not swap the exe: {exc}", "err")
        if not restarted:
            self.log("running from source - install the release build to auto-update", "warn")
            self.update_btn.set_text("UPDATE READY")

    def _offer_play(self, exe):
        self.game_exe = exe
        self.play_btn.pack(side="left", padx=(0, 0))
        self.log(f"play button ready: {os.path.basename(exe)}", "ok")

    def play_game(self):
        exe = self.game_exe
        if not exe or not os.path.isfile(exe):
            folder = self.current_install_dir()
            exe = installer.find_game_exe(folder, self.selected["name"] if self.selected else "")
        if not exe:
            self._toast("no game executable found - use BROWSE to set the folder", "warn")
            return
        self.game_exe = exe
        installer.launch_exe(exe, on_log=self.log)

    def check_updates(self, manual=False):
        threading.Thread(target=self._update_probe, args=(manual,), daemon=True).start()

    def _update_probe(self, manual):
        info = updater.check()
        if not info:
            if manual:
                self.log(f"no newer build than {VERSION}", "ok")
            return
        self.queue.put(("update_available", info))

    def install_update(self):
        if not self.update_info:
            return
        self.update_btn.set_enabled(False)
        self.update_btn.set_text("DOWNLOADING")
        threading.Thread(target=self._update_fetch, args=(self.update_info,), daemon=True).start()

    def _update_fetch(self, info):
        try:
            path = updater.download(
                info, config.DOWNLOAD_DIR,
                on_progress=lambda done, total: self.queue.put(
                    ("update_progress", done, total)))
            self.queue.put(("update_ready", path))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("error", f"update failed: {exc}"))

    def open_settings(self):
        SettingsWindow(self)

    def _on_close(self):
        try:
            self.cfg["geometry"] = self.geometry()
            config.save(self.cfg)
        except OSError:
            pass
        self.destroy()

    def _pump(self):
        try:
            while True:
                item = self.queue.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._append_log(item[1], item[2] if len(item) > 2 else "")
                elif kind == "progress":
                    self.progress.set(item[1])
                    self.progress_label.configure(text=f"{int(item[1] * 100)}%")
                    if len(item) > 2 and item[2]:
                        self.stage_label.configure(text=item[2])
                elif kind == "path":
                    self.path_var.set(item[1])
                elif kind == "game_exe":
                    self._offer_play(item[1])
                elif kind == "update_available":
                    self._on_update_available(item[1])
                elif kind == "update_progress":
                    done, total = item[1], max(item[2], 1)
                    self.update_btn.set_text(f"UPDATE {int(done * 100 / total)}%")
                elif kind == "update_ready":
                    self._apply_update(item[1])
                elif kind == "sync_progress":
                    done, total = item[1], max(item[2], 1)
                    self.progress.set(done / total)
                    self.progress_label.configure(text=f"{int(done * 100 / total)}%")
                    self.footer_label.configure(text=f"indexing catalog  {done}/{total} pages")
                elif kind == "synced":
                    total, last = catalog.stats()
                    self.sync_btn.set_enabled(True)
                    self.progress.set(1.0)
                    self._set_status("IDLE", theme.MUTED)
                    self._update_footer(total, last)
                    self._refresh_rail()
                    self._refresh()
                    self.log(f"catalog synced: {total:,} games", "ok")
                elif kind == "detail":
                    if self.selected and len(item) > 2 and self.selected["url"] == item[2]:
                        self._show_mirrors(item[1])
                elif kind == "detail_failed":
                    self.log(f"page fetch failed: {item[1]}", "warn")
                    if self.selected and len(item) > 2 and self.selected["url"] == item[2]:
                        self._show_mirrors(site.GamePage("", "", "", candidates=[]))
                elif kind == "installs":
                    self._show_installs(item[1], item[2] if len(item) > 2 else None)
                elif kind == "busy":
                    self._set_busy(item[1])
                elif kind == "status":
                    self._set_status(item[1], item[2])
                elif kind == "error":
                    self._append_log(item[1], "err")
                    self._toast(item[1], "err")
        except queue.Empty:
            pass

        if self.busy:
            stage = self.stage_label.cget("text")
            if stage != getattr(self, "_last_stage", ""):
                self._last_stage = stage
                self._stage_since = time.time()
            elif time.time() - getattr(self, "_stage_since", time.time()) > 30:
                self._stage_since = time.time()
                self.log(f"still working: {stage}", "warn")

        updated = self.cover_loader.drain()
        if updated:
            for _game_id, (item_id, url, _x, _y) in list(self._cover_items.items()):
                if url in updated:
                    self.canvas.itemconfigure(item_id, image=self.cover_loader.images[url])
        big_updated = self.big_loader.drain()
        if big_updated and self.selected and self._big_cover_item is None:
            self._draw_big_cover(self.selected)
        self.after(60, self._pump)


class SettingsWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.cfg = app.cfg
        self.configure(bg=theme.BG)
        self.title("Settings")
        self.geometry("560x470")
        self.resizable(False, False)
        self.transient(app)
        self.grab_set()
        icon = resource_path("assets/icon.ico")
        if os.path.isfile(icon):
            try:
                self.iconbitmap(icon)
            except tk.TclError:
                pass

        tk.Label(self, text="SETTINGS", bg=theme.SURFACE, fg=theme.TEXT,
                 font=theme.font(13, "bold"), anchor="w").pack(fill="x", padx=20, pady=(0, 0), ipady=14)

        body = tk.Frame(self, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=20, pady=16)

        self._path_row(body, "DOWNLOAD FOLDER", "download_dir")
        self._path_row(body, "CACHE FOLDER", "cache_dir", readonly=True)

        cache_size = 0
        cache_dir = config.CACHE_DIR
        if os.path.isdir(cache_dir):
            for name in os.listdir(cache_dir):
                try:
                    cache_size += os.path.getsize(os.path.join(cache_dir, name))
                except OSError:
                    pass
        tk.Label(body, text=f"cover cache: {installer.human_size(cache_size)}  |  "
                            f"free space: {installer.human_size(installer.free_space(config.APP_DIR))}",
                 bg=theme.BG, fg=theme.MUTED, font=theme.font(8)).pack(anchor="w", pady=(0, 10))

        self.toggles = {}
        for key, label in (
                ("check_updates", "Check GitHub for new builds on start"),
                ("auto_install_updates", "Install updates by themselves and restart"),
                ("auto_launch", "Start the game when the install finishes"),
                ("ghost_install", "Install completely invisibly (no setup window at all)"),
                ("auto_run_setup", "Run the package installer"),
                ("copy_leftovers", "Copy package files into the game folder first"),
                ("elevate", "Allow an admin prompt if the folder is protected")):
            var = tk.BooleanVar(value=bool(self.cfg.get(key, True)))
            self.toggles[key] = var
            tk.Checkbutton(body, text=label, variable=var, bg=theme.BG, fg=theme.TEXT,
                           activebackground=theme.BG, activeforeground=theme.TEXT,
                           selectcolor=theme.SURFACE_ALT, highlightthickness=0, bd=0,
                           anchor="w", font=theme.font(9)).pack(fill="x", pady=2)

        actions = tk.Frame(body, bg=theme.BG)
        actions.pack(fill="x", pady=(18, 0))
        widgets.RoundedButton(actions, "SAVE", self._save, width=120, height=38).pack(side="left")
        widgets.RoundedButton(actions, "FULL RESYNC", self._full_sync, width=130, height=38,
                              fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).pack(side="left", padx=8)
        widgets.RoundedButton(actions, "CHECK UPDATE", self._check_updates_now, width=136,
                              height=38, fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).pack(side="left", padx=8)
        widgets.RoundedButton(actions, "OPEN FOLDER", self._open_appdir, width=124, height=38,
                              fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).pack(side="left")
        widgets.RoundedButton(actions, "CLOSE", self.destroy, width=90, height=38,
                              fill=theme.SURFACE_ALT, hover=theme.BORDER,
                              fg=theme.TEXT).pack(side="right")

    def _path_row(self, parent, label, key, readonly=False):
        frame = tk.Frame(parent, bg=theme.BG)
        frame.pack(fill="x", pady=(0, 10))
        tk.Label(frame, text=label, bg=theme.BG, fg=theme.MUTED,
                 font=theme.font(8, "bold")).pack(anchor="w")
        row = tk.Frame(frame, bg=theme.BG)
        row.pack(fill="x", pady=(4, 0))
        value = self.cfg.get(key) or (config.CACHE_DIR if key == "cache_dir" else config.DOWNLOAD_DIR)
        var = tk.StringVar(value=value)
        entry = tk.Entry(row, textvariable=var, bg=theme.SURFACE_ALT, fg=theme.MUTED if readonly else theme.TEXT,
                         insertbackground=theme.TEXT, relief="flat", font=theme.font(9),
                         highlightthickness=1, highlightbackground=theme.BORDER)
        if readonly:
            entry.bind("<Key>", lambda _e: "break")
        entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        if not readonly:
            widgets.RoundedButton(row, "BROWSE", lambda: self._browse(key, var), width=86,
                                  height=30, fill=theme.SURFACE_ALT, hover=theme.BORDER,
                                  fg=theme.TEXT).pack(side="left")
        setattr(self, f"var_{key}", var)

    def _browse(self, key, var):
        chosen = filedialog.askdirectory(title="Pick a folder", initialdir=var.get() or None)
        if chosen:
            var.set(chosen)

    def _save(self):
        download_dir = self.var_download_dir.get().strip()
        if download_dir:
            os.makedirs(download_dir, exist_ok=True)
            self.cfg["download_dir"] = download_dir
        for key, var in self.toggles.items():
            self.cfg[key] = bool(var.get())
        config.save(self.cfg)
        self.app.log("settings saved", "ok")
        self.destroy()

    def _check_updates_now(self):
        for key, var in self.toggles.items():
            self.cfg[key] = bool(var.get())
        self.app.check_updates(manual=True)
        self.app.log("checking github for a newer build")

    def _full_sync(self):
        self.destroy()
        self.app.start_sync(quick=False)

    def _open_appdir(self):
        os.startfile(config.APP_DIR)


def run():
    app = App()
    app.mainloop()
