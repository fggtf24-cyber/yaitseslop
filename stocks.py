"""Стоки по нотбуку — то же, что sorter.py: язык / глава / 1.mp4, 2.jpg…
Глава — строка с «Вступ»/«Глава» и ### или **; «Пошуковий запит: …» — сток с Pexels (у каждого языка свой вариант);
«Файл: …» — копия из папки материалов. Нумерация кадров сквозная внутри главы."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

from core import tr

UA = {"User-Agent": "Mozilla/5.0"}  # Pexels режет запросы без браузерного User-Agent
PER_PAGE = 30
CHAPTER = re.compile(r"\b(?:Вступ(?:ление)?|Глава|Розділ|Intro(?:duction)?|Chapter)\b", re.I)
QUERY = re.compile(r"\b(?:Пошуковий запит|Поисковый запрос|Search query)\b", re.I)
ASSET = re.compile(r"\b(?:Файл|File)\b", re.I)


def pexels_id(token) -> str:
    """ID ролика, не отдельного video_file. Цифры в разрешении, поисковом запросе и имени 1.mp4 не подходят."""
    token = str(token or "").strip().strip("<>\"'")
    if re.fullmatch(r"#?[0-9]{1,18}", token):
        return token.lstrip("#0")
    try:
        u = urlsplit(token if "://" in token else "https://" + token)
    except ValueError:
        return ""
    if u.scheme not in ("https", "http") or not u.hostname or not (u.hostname == "pexels.com" or u.hostname.endswith(".pexels.com")):
        return ""
    m = re.search(r"/(?:video|videos)/(?:[^/]+-)?([0-9]{1,18})/?$", u.path, re.I)
    if not m:
        m = re.match(r"/video-files/([0-9]{1,18})/", u.path, re.I)
    return m[1].lstrip("0") if m else ""


def video_title(video: dict) -> str:
    """Вместо отдельного заголовка Pexels часто отдаёт описание в адресе видео."""
    for field in ("title", "name"):
        value = video.get(field)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:180]
    url = str(video.get("url") or "").strip("<>\"'")
    if pexels_id(url):
        slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        match = re.fullmatch(r"(.+)-[0-9]+", slug)
        if match:
            title = " ".join(unquote(match[1]).replace("-", " ").split())
            if title and title.lower() not in ("video", "free video"):
                return (title[0].upper() + title[1:])[:180]
    tags = video.get("tags") or []
    return ", ".join(t.strip() for t in tags if isinstance(t, str) and t.strip())[:180] if isinstance(tags, list) else ""


def file_digest(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


class Exclusions:
    """Только пользователь меняет исключения. Отдельная таблица sources связывает скачанные байты с ID Pexels."""

    def __init__(self, path: str):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sources (digest TEXT PRIMARY KEY, video_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS excluded (key TEXT PRIMARY KEY, label TEXT NOT NULL, digest TEXT);
                CREATE INDEX IF NOT EXISTS excluded_digest ON excluded(digest);
                CREATE TABLE IF NOT EXISTS stock_titles (
                    key TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', custom TEXT NOT NULL DEFAULT ''
                );
            """)

    def rows(self) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            return [{"key": k, "label": label, "title": title or ""} for k, label, title in db.execute("""
                SELECT e.key, e.label, COALESCE(NULLIF(t.custom,''),t.title)
                FROM excluded e LEFT JOIN stock_titles t ON t.key=e.key ORDER BY e.rowid DESC
            """)]

    @staticmethod
    def _cache_title(db, key, title):
        if title:
            db.execute("""INSERT INTO stock_titles(key,title) VALUES(?,?)
                          ON CONFLICT(key) DO UPDATE SET title=excluded.title WHERE stock_titles.title=''""", (key, title))

    def rename(self, key: str, text: str) -> str:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO stock_titles(key,custom) SELECT key,? FROM excluded WHERE key=?
                          ON CONFLICT(key) DO UPDATE SET custom=excluded.custom""", (" ".join(text.split())[:180], key))
            row = db.execute("SELECT custom,title FROM stock_titles WHERE key=?", (key,)).fetchone()
            return (row[0] or row[1]) if row else ""

    def lookup_title(self, key: str, api_key: str) -> str:
        if not api_key or not re.fullmatch(r"id:[1-9][0-9]{0,17}", key):
            return ""
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("""SELECT t.custom,t.title FROM excluded e
                                LEFT JOIN stock_titles t ON t.key=e.key WHERE e.key=?""", (key,)).fetchone()
            if not row or any(row):
                return (row[0] or row[1]) if row else ""
            vid = key[3:]
            req = Request(f"https://api.pexels.com/v1/videos/videos/{vid}", headers={**UA, "Authorization": api_key})
            with urlopen(req, timeout=6) as response:
                video = json.load(response)
            if pexels_id(video.get("id")) != vid:
                return ""
            title = video_title(video)
            self._cache_title(db, key, title)
            return title

    def _add(self, entries) -> int:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany("INSERT OR IGNORE INTO excluded(key,label,digest) VALUES(?,?,?)", entries)
            return db.total_changes

    def add_text(self, text: str) -> dict:
        tokens = [s for s in re.split(r"[\s,;]+", text.strip()) if s]
        tokens_ids = [(s, pexels_id(s)) for s in tokens]
        invalid = [s for s, vid in tokens_ids if not vid]
        valid = [("id:" + vid, "", None) for _, vid in tokens_ids if vid]
        added = self._add(valid)
        with closing(sqlite3.connect(self.path)) as db, db:
            for token, vid in tokens_ids:
                if vid and "/" in token:
                    self._cache_title(db, "id:" + vid, video_title({"url": token}))
        return {"added": added, "duplicates": len(valid) - added, "invalid": invalid}

    def add_files(self, paths: list[str], progress=None) -> dict:
        entries, invalid = [], []
        with closing(sqlite3.connect(self.path)) as db:
            for i, path in enumerate(paths):
                path = os.fspath(path)
                if progress:
                    progress(i + 1, len(paths))
                try:
                    if not os.path.getsize(path):
                        raise ValueError("пустой файл")
                    digest = file_digest(path)
                except (OSError, ValueError):
                    invalid.append(os.path.basename(path))
                    continue
                known = db.execute("SELECT video_id FROM sources WHERE digest=?", (digest,)).fetchone()
                name = os.path.basename(path)
                # Исходное имя с сайта, например 856857-hd_1920_1080_25fps.mp4.
                named = re.fullmatch(r"([0-9]{1,18})-(?:sd|hd|uhd|4k)_\d+_\d+(?:_[\d.]+fps)?\.mp4", name, re.I)
                vid = known[0] if known else pexels_id(named[1]) if named else ""
                key = "id:" + vid if vid else "file:" + digest
                entries.append((key, path, digest))
        added = self._add(entries)
        return {"added": added, "duplicates": len(entries) - added, "invalid": invalid}

    def remove(self, key: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM excluded WHERE key=?", (key,))
            db.execute("UPDATE stock_titles SET custom='' WHERE key=?", (key,))

    def source_id(self, digest):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT video_id FROM sources WHERE digest=?", (digest,)).fetchone()
            return row[0] if row else None

    def blocked(self, vid: str, digest: str | None = None) -> bool:
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT 1 FROM excluded WHERE key=? OR digest=? LIMIT 1", ("id:" + vid, digest)).fetchone() is not None

    def remember_source(self, digest: str, vid: str, title: str = "") -> None:
        if vid:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT OR REPLACE INTO sources VALUES(?,?)", (digest, vid))
                self._cache_title(db, "id:" + vid, title)


def search(query: str, key: str, page: int = 1) -> list[dict]:
    q = urlencode({"query": query, "per_page": PER_PAGE, "page": page, "orientation": "landscape"})
    with urlopen(Request(f"https://api.pexels.com/v1/videos/search?{q}", headers={**UA, "Authorization": key}), timeout=30) as r:
        return json.load(r).get("videos", [])


def download(url: str, path: str, stop=None) -> str:
    """Запись во временный файл. Считаем отпечаток на лету, повторно читать видео с диска не нужно."""
    h = hashlib.sha256()
    with urlopen(Request(url, headers=UA), timeout=60) as r, open(path, "wb") as f:
        while chunk := r.read(1 << 20):
            if stop and stop.is_set():
                return ""
            h.update(chunk)
            f.write(chunk)
        if f.tell() == 0 or (r.headers.get("Content-Length") and f.tell() != int(r.headers["Content-Length"])):
            raise OSError(tr("видео скачалось не полностью", "incomplete video download", "відео завантажилося не повністю"))
    return h.hexdigest()


def pick(videos: list[dict], n: int, min_dur: float) -> list[dict]:
    """Сначала выбираем ролики от min_dur секунд, затем короткие без повторов."""
    longs = [v for v in videos if (v.get("duration") or 0) >= min_dur]
    longs += [v for v in videos if v not in longs][:max(0, n - len(longs))]
    return longs[:n]


def best_file(video: dict, max_w: int) -> dict:
    """Самый широкий файл, но не шире max_w (0 — без ограничения: 4K весит в разы больше, а в Full HD всё равно ужмётся)."""
    files = sorted(video["video_files"], key=lambda f: f.get("width") or 0, reverse=True)
    return next((f for f in files if max_w and (f.get("width") or 0) <= max_w), files[0])


def _candidates(query, key, min_dur, max_w, exclusions, stats, stop, log):
    """Сначала фильтруем ID видеоролика, затем выбираем его разрешение. За новой страницей идём по необходимости."""
    seen, page = set(), 1
    while not (stop and stop.is_set()):
        try:
            results = search(query, key) if page == 1 else search(query, key, page)
        except Exception as e:
            log(tr("  [!] Ошибка поиска на Pexels по запросу «{0}» — {1}",
                   "  [!] Pexels search failed for “{0}” — {1}",
                   "  [!] Помилка пошуку на Pexels за запитом «{0}» — {1}").format(query, e))
            return
        before = len(seen)
        for v in pick(results, len(results), min_dur):
            if stop and stop.is_set():
                return
            variants = [f for f in v.get("video_files") or [] if f.get("link")]
            if not variants:
                continue
            vid = pexels_id(v.get("id")) or pexels_id(v.get("url")) or pexels_id(variants[0]["link"])
            tag = vid or variants[0]["link"]
            if not tag or tag in seen:
                continue
            seen.add(tag)
            if exclusions and vid and exclusions.blocked(vid):
                stats["excluded"] += 1
                continue
            yield vid, v, best_file({"video_files": variants}, max_w)
        if len(results) < PER_PAGE or len(seen) == before:
            return
        page += 1


def _fetch(query, paths, key, min_dur, max_w, exclusions, stats, stop, log, avoid=(), verify=None):
    todo = [p for p in paths if not os.path.isfile(p)]
    stats["skipped"] += len(paths) - len(todo)
    if not todo:
        return
    log(f"  [⬇] «{query}»")
    candidates = _candidates(query, key, min_dur, max_w, exclusions, stats, stop, log)
    used = {file_digest(p) for p in [*paths, *avoid] if os.path.isfile(p)}
    ids = {exclusions.source_id(d) for d in used} if exclusions else set()
    for i, p in enumerate(paths):
        if os.path.isfile(p):
            continue
        while not (stop and stop.is_set()):
            choice = next(candidates, None)
            if not choice:
                if not (stop and stop.is_set()):
                    stats["unfilled"] += 1
                    log(tr("  [!] Для языка {0} нет доступных видео по запросу «{1}»",
                           "  [!] No clips available for language {0} for “{1}”",
                           "  [!] Для мови {0} немає доступних відео за запитом «{1}»").format(i + 1, query))
                break
            vid, video, variant = choice
            if vid and (vid in ids or (exclusions and exclusions.blocked(vid))):
                stats["excluded"] += 1
                continue
            tmp = p + ".part"
            try:
                digest = download(variant["link"], tmp, stop)
                if stop and stop.is_set():
                    return
                if not isinstance(digest, str) or not digest:
                    digest = file_digest(tmp)
                if digest in used:
                    continue
                if verify:
                    verify(tmp)
                if exclusions:
                    if exclusions.blocked(vid, digest):
                        stats["excluded"] += 1
                        log(tr("      Пропускаю совпадение с файлом из исключений", "      Skipping a match on the exclusion list",
                               "      Пропускаю збіг із файлом у списку винятків"))
                        continue
                    exclusions.remember_source(digest, vid, video_title(video) or query[:180])
                os.replace(tmp, p)
            except Exception as e:
                log(tr("      [!] Ошибка загрузки", "      [!] Download failed", "      [!] Помилка завантаження") + f" — {e}")
                stats["unfilled"] += 1
                break
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            used.add(digest)
            ids.add(vid)
            stats["stocks"] += 1
            short = tr(" · короче минимума", " · below minimum length", " · коротше за мінімум") if (video.get("duration") or 0) < min_dur else ""
            number = f" · ID {vid}" if vid else ""
            label = tr("язык {0} · {1} с", "language {0} · {1} s", "мова {0} · {1} с").format(i + 1, video.get("duration") or "?")
            size = f"{variant.get('width') or '?'}×{variant.get('height') or '?'}"
            log(f"      {label}, {size}{number}{short} → {os.path.basename(p)}")
            break
        if stop and stop.is_set():
            return


def clean(line: str, marker: re.Match) -> str:
    return line[marker.end():].replace("**", "").replace("|", "").strip().lstrip(":").strip("`\"' ")


def run(story: str, materials: str, out: str, key: str, langs: int = 3, min_dur: float = 15, max_w: int = 1920,
        log=print, stop=None, exclusions: Exclusions | None = None) -> dict:
    os.makedirs(out, exist_ok=True)
    with open(story, encoding="utf-8-sig") as f:
        lines = [l.strip() for l in f]
    ch, item, stats = -1, 1, {"stocks": 0, "files": 0, "skipped": 0, "missing": 0, "excluded": 0, "unfilled": 0}
    for line in lines:
        if stop and stop.is_set():
            break
        if not line:
            continue
        query_marker, file_marker = QUERY.search(line), ASSET.search(line)
        if not query_marker and not file_marker and CHAPTER.search(line) and ("###" in line or "**" in line):
            ch, item = ch + 1, 1
            for li in range(1, langs + 1):
                os.makedirs(os.path.join(out, str(li), str(ch)), exist_ok=True)
            log("\n📁 " + tr("Глава", "Chapter", "Розділ") + f" {ch}")
            continue
        if ch < 0:
            continue
        if query_marker and (not file_marker or query_marker.start() < file_marker.start()):
            query = clean(line, query_marker)
            if not query:
                continue
            paths = [os.path.join(out, str(li), str(ch), f"{item}.mp4") for li in range(1, langs + 1)]
            item += 1
            _fetch(query, paths, key, min_dur, max_w, exclusions, stats, stop, log)
            continue
        if file_marker:
            name = clean(line, file_marker)
            if not name:
                continue
            src = os.path.join(materials, name) if materials else ""
            if src and os.path.isfile(src):
                dst = f"{item}{os.path.splitext(name)[1]}"
                log(f"  [📂] {name} → {ch}/{dst}")
                for li in range(1, langs + 1):
                    shutil.copy2(src, os.path.join(out, str(li), str(ch), dst))
                stats["files"] += 1
            else:
                log(tr("  [!] Нет файла в материалах — «{0}»", "  [!] File missing from assets — “{0}”",
                       "  [!] Немає файлу в матеріалах — «{0}»").format(name))
                stats["missing"] += 1
            item += 1
    cancelled = bool(stop and stop.is_set())
    if cancelled:
        log(tr("⏹ Остановлено", "⏹ Stopped", "⏹ Зупинено"))
    elif ch < 0:
        raise ValueError(tr("Не нашёл глав. Добавь заголовок «### Глава 1» перед первой строкой со стоком.",
                            "No chapters found. Add “### Chapter 1” before the first stock footage request.",
                            "Розділів не знайдено. Додай заголовок «### Розділ 1» перед першим пошуковим запитом."))
    return {**stats, "dir": out, "chapters": ch + 1, "cancelled": cancelled}
