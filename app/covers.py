import hashlib
import io
import os
import queue
import threading
from concurrent.futures import ThreadPoolExecutor

import requests

from . import config, site

try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except ImportError:  # pillow missing - cards fall back to colour blocks
    HAS_PIL = False


class CoverLoader:
    """Fetches web covers off-thread; PhotoImage objects are built on the UI thread."""

    def __init__(self, size=(176, 99), workers=6):
        self.size = size
        self.key = "x".join(str(int(v)) for v in size)
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": site.UA, "Referer": site.BASE + "/"})
        self.images = {}
        self.pending = set()
        self.done = queue.Queue()
        self.lock = threading.Lock()

    def request(self, url):
        if not url or not HAS_PIL:
            return None
        with self.lock:
            if url in self.images:
                return self.images[url]
            if url in self.pending:
                return None
            self.pending.add(url)
        self.pool.submit(self._fetch, url)
        return None

    def _cache_path(self, url):
        digest = hashlib.sha1(f"{url}|{self.key}".encode("utf-8")).hexdigest()
        return os.path.join(config.CACHE_DIR, f"{digest}.png")

    def _fetch(self, url):
        try:
            cached = self._cache_path(url)
            if os.path.isfile(cached):
                image = Image.open(cached).convert("RGB")
                self.done.put((url, image))
                return
            response = self.session.get(url, timeout=20)
            response.raise_for_status()
            image = Image.open(io.BytesIO(response.content)).convert("RGB")
            image = image.resize(self.size, Image.LANCZOS)
            os.makedirs(config.CACHE_DIR, exist_ok=True)
            image.save(cached, "PNG")
            self.done.put((url, image))
        except Exception:  # noqa: BLE001 - a broken cover is cosmetic only
            self.done.put((url, None))

    def drain(self):
        """Call from the UI thread. Returns urls whose image became available."""
        updated = []
        while True:
            try:
                url, image = self.done.get_nowait()
            except queue.Empty:
                break
            with self.lock:
                self.pending.discard(url)
            if image is None:
                continue
            photo = ImageTk.PhotoImage(image)
            self.images[url] = photo
            updated.append(url)
        return updated
