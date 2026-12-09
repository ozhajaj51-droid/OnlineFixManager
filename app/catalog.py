import math
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import requests

from . import config, site

BASE = site.BASE
CATALOG_PATH = "polnyy-spisok-igr-na-sayte"
DB_PATH = os.path.join(config.APP_DIR, "catalog.db")

ITEM_RE = re.compile(r'<li[^>]*class="[^"]*ftp-top50__item[^"]*"[^>]*>(.*?)</li>', re.S | re.I)
LINK_RE = re.compile(r'<a[^>]+href="(https://freetp\.org/[^"]+?\.html)"', re.I)
IMG_RE = re.compile(r'<img[^>]+src="([^"]+)"', re.I)
NAME_RE = re.compile(r'<b[^>]*class="[^"]*ftp-top50__name[^"]*"[^>]*>(.*?)</b>', re.S | re.I)
TAGS_RE = re.compile(r'<span[^>]*class="[^"]*ftp-catalog__tags[^"]*"[^>]*>(.*?)</span>', re.S | re.I)
SUMMARY_RE = re.compile(r'([\d\s,]+)\s*(?:из|of)\s*([\d\s,]+)', re.I)
TAG_RE = re.compile(r"<[^>]+>")
ID_RE = re.compile(r"/(\d+)-")
CYR_RE = re.compile(r"[\u0400-\u04FF]")

CATEGORY_LABELS = {
    "po-seti": "ONLINE CO-OP",
    "games": "GAMES",
    "files": "FILES",
    "reviews": "REVIEWS",
    "novosti": "NEWS",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY,
    url TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    raw_name TEXT,
    category TEXT,
    thumb TEXT,
    tags TEXT,
    seen_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_games_name ON games(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_games_cat ON games(category);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _connect():
    os.makedirs(config.APP_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def clean_name(raw):
    text = re.sub(r"\s+", " ", TAG_RE.sub(" ", raw or "")).strip()
    text = re.sub(r"\s*[\u2013\u2014-]\s*(?:\u0438\u0433\u0440|\u043e\u043d\u043b\u0430\u0439\u043d).*$", "",
                  text, flags=re.I)
    match = CYR_RE.search(text)
    if match and match.start() > 2:
        text = text[: match.start()]
    cleaned = text.strip(" \u2013\u2014-/|,")
    if not cleaned:
        cleaned = re.sub(r"\s+", " ", TAG_RE.sub(" ", raw or "")).strip()
    return cleaned


KNOWN_SECTIONS = {"po-seti", "games", "files", "reviews", "novosti"}


def _category_for(url):
    parts = [p for p in urlparse(url).path.split("/") if p]
    head = parts[0] if parts else "misc"
    if head.endswith(".html") or head not in KNOWN_SECTIONS:
        return "misc"
    if head == "games" and len(parts) > 2:
        return f"games/{parts[1]}"
    return head


def parse_catalog_page(html):
    rows = []
    seen = set()
    for block in ITEM_RE.finditer(html):
        chunk = block.group(1)
        link = LINK_RE.search(chunk)
        if not link:
            continue
        url = link.group(1)
        if url in seen:
            continue
        seen.add(url)
        id_match = ID_RE.search(url)
        game_id = int(id_match.group(1)) if id_match else abs(hash(url)) % (10 ** 9)
        raw_name = ""
        name_match = NAME_RE.search(chunk)
        if name_match:
            raw_name = name_match.group(1)
        if not raw_name:
            alt = re.search(r'alt="([^"]*)"', chunk)
            raw_name = alt.group(1) if alt else url
        img = IMG_RE.search(chunk)
        thumb = img.group(1) if img else ""
        if thumb.startswith("//"):
            thumb = "https:" + thumb
        elif thumb.startswith("/"):
            thumb = BASE + thumb
        tags_match = TAGS_RE.search(chunk)
        tags = re.sub(r"\s+", " ", TAG_RE.sub(",", tags_match.group(1))).strip(", ") if tags_match else ""
        rows.append({
            "id": game_id,
            "url": url,
            "name": clean_name(raw_name),
            "raw_name": re.sub(r"\s+", " ", TAG_RE.sub(" ", raw_name)).strip(),
            "category": _category_for(url),
            "thumb": thumb,
            "tags": tags[:300],
        })
    return rows


class Catalog:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": site.UA, "Accept-Language": "ru,en;q=0.9"})

    def _page_url(self, page):
        return f"{BASE}/index.php?do=static&page={CATALOG_PATH}&catalog_page={page}"

    def _fetch_page(self, page, timeout=30):
        response = self.session.get(self._page_url(page), timeout=timeout)
        response.raise_for_status()
        return response.text

    def total_on_site(self):
        html = self._fetch_page(1)
        match = SUMMARY_RE.search(TAG_RE.sub(" ", html))
        if match:
            try:
                return int(match.group(2).replace(",", "").replace(" ", ""))
            except ValueError:
                pass
        return None

    def known_urls(self):
        conn = _connect()
        try:
            return {row["url"] for row in conn.execute("SELECT url FROM games")}
        finally:
            conn.close()

    def sync(self, on_log=None, on_progress=None, workers=6, quick=False):
        on_log = on_log or (lambda _m: None)
        on_progress = on_progress or (lambda _done, _total: None)
        html = self._fetch_page(1)
        first = parse_catalog_page(html)
        text = TAG_RE.sub(" ", html)
        total = None
        match = SUMMARY_RE.search(text)
        if match:
            try:
                total = int(match.group(2).replace(",", "").replace(" ", ""))
            except ValueError:
                total = None
        pages = max(1, math.ceil(total / 100)) if total else 34
        if quick:
            pages = min(pages, 4)
            on_log(f"quick sync: newest {pages} pages of {total or '?'} games")
        else:
            on_log(f"catalog reports {total or '?'} games across {pages} pages")

        results = list(first)
        on_progress(1, pages)
        lock_pages = list(range(2, pages + 1))

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(self._fetch_page, page): page for page in lock_pages}
            finished = 1
            for future in futures:
                page = futures[future]
                try:
                    rows = parse_catalog_page(future.result())
                except Exception as exc:  # noqa: BLE001 - a dead page should not kill the sync
                    on_log(f"page {page} failed: {exc}")
                    rows = []
                results.extend(rows)
                finished += 1
                on_progress(finished, pages)

        conn = _connect()
        added = 0
        try:
            now = int(time.time())
            for row in results:
                cur = conn.execute(
                    "INSERT INTO games (id, url, name, raw_name, category, thumb, tags, seen_at) "
                    "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET "
                    "name=excluded.name, raw_name=excluded.raw_name, category=excluded.category, "
                    "thumb=excluded.thumb, tags=excluded.tags, seen_at=excluded.seen_at",
                    (row["id"], row["url"], row["name"], row["raw_name"], row["category"],
                     row["thumb"], row["tags"], now))
                added += cur.rowcount
            conn.execute("INSERT INTO meta (key, value) VALUES ('last_sync', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(now),))
            conn.commit()
        finally:
            conn.close()
        return added

CATEGORY_TITLES = {
    "misc": "OTHER PAGES",
    "games": "GAMES",
    "games/neobychnye-ili-dazhe-strannye": "WEIRD",
    "games/ps1": "PS1",
    "singleplayer": "SINGLEPLAYER",
    "po-seti": "ONLINE CO-OP",
    "games/mods": "MODS",
    "games/ps1-games": "PS1",
    "games/sega-games": "SEGA",
    "games/dandy-games": "DENDY",
    "games/mini-games": "MINI GAMES",
    "files": "FILES",
    "reviews": "REVIEWS",
    "novosti": "NEWS",
}


def category_title(slug):
    if slug in CATEGORY_TITLES:
        return CATEGORY_TITLES[slug]
    return slug.replace("games/", "").replace("-", " ").upper()


def stats():
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
        row = conn.execute("SELECT value FROM meta WHERE key='last_sync'").fetchone()
        last = int(row["value"]) if row else 0
        return total, last
    finally:
        conn.close()


def categories():
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT category, COUNT(*) AS n FROM games GROUP BY category ORDER BY n DESC").fetchall()
        return [(row["category"], row["n"]) for row in rows if row["category"]]
    finally:
        conn.close()


def _where(text, category):
    clauses = []
    params = []
    if text:
        clauses.append("(name LIKE ? COLLATE NOCASE OR raw_name LIKE ? COLLATE NOCASE)")
        like = f"%{text}%"
        params.extend([like, like])
    if category:
        if category.endswith("*"):
            clauses.append("category LIKE ?")
            params.append(category[:-1] + "%")
        else:
            clauses.append("category = ?")
            params.append(category)
    sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return sql, params


def count_games(text="", category=None):
    conn = _connect()
    try:
        sql, params = _where(text, category)
        return conn.execute("SELECT COUNT(*) FROM games" + sql, params).fetchone()[0]
    finally:
        conn.close()


def page_games(text="", category=None, limit=24, offset=0):
    conn = _connect()
    try:
        sql, params = _where(text, category)
        rows = conn.execute(
            "SELECT id, url, name, raw_name, category, thumb, tags FROM games" + sql +
            " ORDER BY name COLLATE NOCASE LIMIT ? OFFSET ?", params + [limit, offset]).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_game(game_id):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()
