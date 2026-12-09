import re
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import requests

BASE = "https://freetp.org"
SEARCH_URL = BASE + "/index.php"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

ARCHIVE_EXT = (".zip", ".rar", ".7z", ".tar", ".gz", ".exe", ".msi")
CARD_RE = re.compile(
    r'<h2[^>]*class="[^"]*game-card__title[^"]*"[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
    re.S | re.I)
FALLBACK_CARD_RE = re.compile(
    r'<article[^>]*class="[^"]*(?:game-card|short-story)[^"]*"[^>]*>(.*?)</article>', re.S | re.I)
ANCHOR_RE = re.compile(r'<a[^>]+href="([^"]+)"', re.I)
CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
TAG_RE = re.compile(r"<[^>]+>")
GETFILE_RE = re.compile(r"getfile-(\d+)", re.I)


@dataclass
class SearchResult:
    title: str
    name: str
    url: str
    category: str = ""


@dataclass
class Candidate:
    url: str
    label: str
    kind: str  # "direct" | "getfile" | "host"


@dataclass
class GamePage:
    title: str
    name: str
    url: str
    cover: str = ""
    description: str = ""
    candidates: list = field(default_factory=list)


def strip_tags(value):
    return re.sub(r"\s+", " ", TAG_RE.sub(" ", value or "")).strip()


def game_name(raw_title):
    """Site titles look like 'Dark Souls II: Scholar ... играть по сети бесплатно'.
    The latin prefix is the real game name; cut at the first cyrillic run."""
    text = strip_tags(raw_title)
    match = CYRILLIC_RE.search(text)
    if match and match.start() > 2:
        text = text[: match.start()]
    text = text.strip(" /-|,")
    text = re.sub(r"\s+", " ", text)
    return text or strip_tags(raw_title)


def looks_like_archive(url):
    path = urlparse(url).path.lower()
    return path.endswith(ARCHIVE_EXT)


class Client:
    def __init__(self, on_log=None):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru,en;q=0.9",
            "Referer": BASE + "/",
        })
        self.on_log = on_log or (lambda _msg: None)

    def _get(self, url, **kwargs):
        last_error = None
        for attempt in range(3):
            try:
                response = self.session.get(url, timeout=30, **kwargs)
                response.raise_for_status()
                return response
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(1.2 * (attempt + 1))
        raise RuntimeError(f"HTTP failed: {last_error}")

    def search(self, query, limit=30):
        params = {"do": "search", "subaction": "search", "story": query}
        response = self._get(SEARCH_URL, params=params)
        html = response.text
        results = []
        seen = set()
        for match in CARD_RE.finditer(html):
            url = urljoin(BASE + "/", match.group(1))
            if url in seen:
                continue
            seen.add(url)
            title = strip_tags(match.group(2))
            if not title:
                continue
            category = "online-fix" if "/po-seti/" in url else urlparse(url).path.strip("/").split("/")[0]
            results.append(SearchResult(title=title, name=game_name(title), url=url, category=category))
            if len(results) >= limit:
                break
        if not results:
            for block in FALLBACK_CARD_RE.finditer(html):
                for anchor in ANCHOR_RE.finditer(block.group(1)):
                    url = urljoin(BASE + "/", anchor.group(1))
                    if not url.endswith(".html") or url in seen:
                        continue
                    seen.add(url)
                    title = game_name(url.rsplit("/", 1)[-1])
                    results.append(SearchResult(title=title, name=title, url=url, category="result"))
                    if len(results) >= limit:
                        return results
        return results

    def article(self, url):
        response = self._get(url)
        html = response.text
        title_match = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I) or \
                      re.search(r"<title>(.*?)</title>", html, re.S | re.I)
        raw_title = strip_tags(title_match.group(1)) if title_match else url
        name = game_name(raw_title)
        cover = ""
        og = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', html, re.I)
        if og:
            cover = urljoin(BASE + "/", og.group(1))
        desc = ""
        ogd = re.search(r'<meta[^>]+(?:property|name)="(?:og:)?description"[^>]+content="([^"]+)"', html, re.I)
        if ogd:
            desc = strip_tags(ogd.group(1))[:600]

        candidates = []
        seen = set()
        for anchor in ANCHOR_RE.finditer(html):
            href = anchor.group(1).strip()
            if not href or href.startswith(("#", "javascript:", "mailto:")):
                continue
            full = urljoin(BASE + "/", href)
            if full in seen:
                continue
            seen.add(full)
            if GETFILE_RE.search(full):
                candidates.append(Candidate(full, "site file mirror", "getfile"))
            elif looks_like_archive(full):
                candidates.append(Candidate(full, "direct archive", "direct"))
            elif full.startswith(("https://drive.google", "https://mega.", "https://www.mediafire",
                                   "https://disk.yandex", "https://load.com", "https://pixeldrain")):
                candidates.append(Candidate(full, "file host", "host"))
        order = {"direct": 0, "getfile": 1, "host": 2}
        candidates.sort(key=lambda c: order.get(c.kind, 9))
        return GamePage(title=raw_title, name=name, url=url, cover=cover,
                        description=desc, candidates=candidates)

    def mirror_file_info(self, url):
        """Read the file name/type/size the gate page advertises, before any captcha."""
        try:
            html = self._get(url).text
        except Exception:  # noqa: BLE001 - metadata is optional
            return {}
        name = re.search(r'(?is)\u0418\u043c\u044f:?</b><span>([^<]{2,120})', html)
        kind = re.search(r'(?is)\u0422\u0438\u043f:?</b><span>([^<]{2,40})', html)
        size = re.search(r'(?is)\u0420\u0430\u0437\u043c\u0435\u0440:?</b><span>([^<]{2,24})', html)
        raw_size = size.group(1) if size else ""
        bytes_guess = 0
        match = re.search(r'([\d.,]+)\s*([KMG]?)[Bb]', raw_size)
        if match:
            try:
                value = float(match.group(1).replace(",", "."))
                unit = match.group(2).upper()
                bytes_guess = int(value * (1024 ** {"": 0, "K": 1, "M": 2, "G": 3}[unit]))
            except ValueError:
                bytes_guess = 0
        return {
            "name": (name.group(1).strip() if name else ""),
            "type": (kind.group(1).strip() if kind else ""),
            "size_text": raw_size.strip(),
            "size": bytes_guess,
        }

    def probe(self, url):
        """Return (resolved_url, content_type, content_length) or raise."""
        try:
            head = self.session.head(url, timeout=25, allow_redirects=True)
            if head.status_code >= 400:
                raise RuntimeError(f"HTTP {head.status_code}")
            final = head.url
            ctype = head.headers.get("Content-Type", "")
            length = int(head.headers.get("Content-Length") or 0)
            if not final:
                return None, "text/html", 0
            if "text/html" in ctype.lower():
                page = self._get(url)
                hidden = GETFILE_RE.search(page.text)
                resolved = None
                for pattern in (r'id="dlink"[^>]*value="(https?://[^"]+)"',
                                r'value="(https?://[^"]+\.(?:zip|rar|7z|exe))"'):
                    found = re.search(pattern, page.text, re.I)
                    if found:
                        resolved = found.group(1)
                        break
                if not resolved:
                    return None, "text/html", 0
                head = self.session.head(resolved, timeout=25, allow_redirects=True)
                return head.url, head.headers.get("Content-Type", ""), int(head.headers.get("Content-Length") or 0)
            return final, ctype, length
        except requests.RequestException as exc:
            raise RuntimeError(f"probe failed: {exc}") from exc
