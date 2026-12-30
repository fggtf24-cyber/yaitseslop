"""Яйцеслоп — окно (pywebview) и мост между интерфейсом и core.py."""
import base64
import json
import math
import mimetypes
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import webview

import core
from core import tr
import stocks
import update


def _voice_module():
    update.restore_lumean()
    import lumean
    return lumean


HERE = os.path.dirname(os.path.abspath(sys.argv[0]))
# ffmpeg из установщика лежит в tools/ffmpeg/bin — ставим его первым в PATH, иначе берётся системный
os.environ["PATH"] = os.path.join(HERE, "tools", "ffmpeg", "bin") + os.pathsep + os.environ.get("PATH", "")
SETTINGS = os.path.join(HERE, "settings.json")
PRESETS = os.path.join(HERE, "presets")
TOKEN = secrets.token_urlsafe(16)  # чтобы чужие страницы в браузере не читали файлы через наш сервер
PXLOCK = threading.Lock()
# вкладка «Стоки» (бывший sorter.py): пути и параметры живут в settings.json
STOCK = {"stock_story": "", "stock_materials": "", "stock_out": "", "pexels_key": "",
         "stock_langs": 3, "stock_min": 15, "stock_max_w": 1920}
LUMEAN = {"lumean_key": "", "lumean_out": "", "lumean_slots": []}
MIME = {".mov": "video/mp4", ".m4v": "video/mp4", ".mkv": "video/webm",
        ".avif": "image/avif", ".webp": "image/webp", ".jfif": "image/jpeg"}


def media_server(allowed) -> int:
    """Отдаёт исходники плееру с поддержкой Range (без неё видео не перематывается)."""
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            p = q.get("p", [""])[0]
            if q.get("k", [""])[0] != TOKEN or not allowed(p):
                return self.send_error(404)
            size = os.path.getsize(p)
            a, b = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
            if m and (m[1] or m[2]):
                a, b = (int(m[1]), int(m[2]) if m[2] else size - 1) if m[1] else (max(0, size - int(m[2])), size - 1)
                b = min(b, size - 1)
                if a > b:
                    return self.send_error(416)
            else:
                m = None
            self.send_response(206 if m else 200)
            self.send_header("Content-Type", MIME.get(os.path.splitext(p)[1].lower())
                             or mimetypes.guess_type(p)[0] or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Access-Control-Allow-Origin", "*")  # для WebAudio-усиления звуков переходов в плеере (доступ всё равно по токену)
            self.send_header("Content-Length", str(b - a + 1))
            if m:
                self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
            self.end_headers()
            try:
                with open(p, "rb") as f:
                    f.seek(a)
                    left = b - a + 1
                    while left > 0 and (chunk := f.read(min(1 << 20, left))):
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except OSError:  # плеер оборвал запрос при перемотке — это нормально
                pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def load() -> dict:
    s = {**core.DEFAULTS, "root": "", "music_dir": "", "music": [], "voices": {}, **STOCK, **LUMEAN, "lumean_slots": []}
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            saved = json.load(f)
            s.update(saved)
            if "blur_zoom" in saved:
                for key in ("bg_start", "bg_end"):
                    s[key] = saved.get(key, saved["blur_zoom"])
    except (OSError, ValueError):
        pass
    if not s.get("fast_xml_default"):
        s["premiere_fullhd"] = False
        s["fast_xml_default"] = True
    if "music_level" in s:  # до 1.1 громкость музыки была в % — переводим в dB
        lv = float(s.pop("music_level") or 0)
        s.setdefault("music_db", round(20 * math.log10(lv / 100), 1) if lv > 0 else -60.0)
    if not s["root"] and s["stock_out"] and os.path.isdir(s["stock_out"]):
        sub = os.path.join(s["stock_out"], "Stocks")
        s["root"] = sub if os.path.isdir(sub) else s["stock_out"]
    return s


def _save_json(path, data, indent=None):
    """Запись через соседний временный файл, чтобы прерывание не испортило предыдущую версию."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def taskbar_icon():
    """Иконка-яйцо на панели задач: свой AppUserModelID (иначе Windows группирует с python) + иконка окна."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    ico = os.path.join(HERE, "icon.ico")
    if not os.path.isfile(ico):
        return
    u.LoadImageW.restype = wintypes.HANDLE
    u.LoadImageW.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT)
    u.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value == os.getpid() and u.IsWindowVisible(h):
            found.append(h)
        return True
    u.EnumWindows(cb, 0)
    for h in found:  # ICON_BIG — панель задач и Alt+Tab, ICON_SMALL — заголовок
        for kind, metric in ((1, 11), (0, 49)):
            size = u.GetSystemMetrics(metric) * 2
            u.SendMessageW(h, 0x0080, kind, u.LoadImageW(None, ico, 1, size, size, 0x10))


class Api:
    def __init__(self):
        self.s = load()
        self._voice_bindings = {}
        self._settings_lock = threading.Lock()
        self._edit_lock = threading.Lock()
        core.LANGUAGE = self.s["language"]
        self._excluded = stocks.Exclusions(os.path.join(HERE, "stock-exclusions.sqlite3"))
        self._pxlock = threading.Lock()
        self._pxgen = 0
        self._pxstop = threading.Event()
        self._upd = None
        self.media = f"http://127.0.0.1:{media_server(self._allowed)}/m?k={TOKEN}&p="

    def _allowed(self, p):
        """Плееру можно только файлы из папки проекта, музыки и пресетов."""
        rp = os.path.normcase(os.path.realpath(p))
        return os.path.isfile(rp) and any(
            rp.startswith(os.path.normcase(os.path.realpath(d)) + os.sep)
            for d in (self.s["root"], self.s["music_dir"], PRESETS, *self.s["voices"].values(),
                      *self.s.get("voice_slots", [])) if d)

    def _save(self):
        # WebView вызывает методы из разных потоков, в том числе при быстром переключении темы и языка.
        with self._settings_lock:
            _save_json(SETTINGS, self.s, indent=1)

    def _dialog(self, kind, **kw):
        r = webview.windows[0].create_file_dialog(kind, **kw)
        return list(r) if r else []

    def state(self):
        langs = []
        if self.s["root"] and os.path.isdir(self.s["root"]):
            rows = core.scan(self.s["root"], self.s.get("voice_slots", self.s["voices"]))
            if "voice_slots" not in self.s and rows:
                # Один раз переносим старые настройки открытого проекта в порядке строк.
                self.s["voice_slots"] = [self.s["voices"].get(l["path"], "") for l in rows]
                if any(self.s["voice_slots"]):
                    self._save()
            if rows and len(self.s["voice_slots"]) < len(rows):
                self.s["voice_slots"].extend([""] * (len(rows) - len(self.s["voice_slots"])))
            self._voice_bindings = {l["path"]: l["voice_dir"] for l in rows}
            for l in rows:
                items = [p for ch in l["chapters"] for p in ch["items"]]
                voices = sum(1 for ch in l["chapters"] if ch["voice"])
                langs.append({"name": l["name"], "path": l["path"], "chapters": len(l["chapters"]),
                              "voice_dir": l["voice_dir"], "mismatch": bool(l.get("voice_mismatch")),
                              "videos": sum(core.kind(p) == "video" for p in items),
                              "photos": sum(core.kind(p) == "image" for p in items),
                              "voice": "all" if l["voice"] else f"{voices}/{len(l['chapters'])}" if voices else ""})
        music = [p for p in self.s["music"] if os.path.isfile(p)]
        root_audio = bool(self.s["root"]) and os.path.isdir(self.s["root"]) and any(
            e.is_file() and core.kind(e.path) == "audio" for e in os.scandir(self.s["root"]))
        return {"settings": {k: self.s[k] for k in core.DEFAULTS}, "root": self.s["root"], "langs": langs, "root_audio": root_audio,
                "voice_slots": self.s.get("voice_slots", []),
                "music_paths": music,
                "music_dir": self.s["music_dir"], "music": [os.path.basename(p) for p in music],
                "presets": [{"name": p["name"], "overlay": bool(p["overlay"]),
                             "embedded": bool(p["sound"] and p["sound"] == p["overlay"]),
                             "sound": os.path.basename(p["sound"] or "—"),
                             "media": p["overlay"] or p["sound"], "snd": p["sound"], "video": bool(p["overlay"]), "dur": p["dur"], "cut": p["cut"], "db": p["db"]}
                            for p in sorted(core.presets(PRESETS), key=lambda p: self._fx_names().index(p["name"]))],
                "model": self._model(), "media": self.media, "stock": {k: self.s[k] for k in STOCK},
                "lumean": {k: self.s[k] for k in LUMEAN},
                "version": update.version(), "updatable": update.installed(), "rollbacks": update.rollback_versions(),
                "downloadable_rollback": update.downloadable_rollback(),
                "excluded": self._excluded.rows()}

    # ---------------- ручные исключения Pexels
    def exclude_text(self, text):
        return {**self._excluded.add_text(text), "items": self._excluded.rows()}

    def exclude_remove(self, key):
        self._excluded.remove(key)
        return self._excluded.rows()

    def exclude_rename(self, key, text):
        return self._excluded.rename(key, text)

    def exclude_lookup(self, key):
        try:
            return self._excluded.lookup_title(key, self.s["pexels_key"].strip())
        except HTTPError as exc:
            if exc.code == 404:
                return ""
            raise

    def exclude_pick(self, folder):
        if folder:
            dirs = self._dialog(webview.FileDialog.FOLDER)
            if not dirs:
                return None
            paths = []
            for root, subdirs, names in os.walk(dirs[0]):
                subdirs[:] = [d for d in subdirs if d.lower() not in ("_render", "_premiere") and not d.startswith(".")]
                paths.extend(os.path.join(root, n) for n in names if core.kind(n) == "video")
        else:
            types = ";".join("*" + e for e in sorted(core.VIDEO))
            label = tr("Видео", "Video", "Відео")
            paths = self._dialog(webview.FileDialog.OPEN, allow_multiple=True, file_types=(f"{label} ({types})",))
            if not paths:
                return None
        if not paths:
            raise ValueError(tr("Не нашёл видео в этой папке", "No video files found in this folder", "У цій папці немає відео"))
        win = webview.windows[0]
        result = self._excluded.add_files(paths, lambda i, n: win.evaluate_js(f"onExclusionProgress({i}, {n})"))
        return {**result, "items": self._excluded.rows()}

    # ---------------- стоки по нотбуку
    def reveal(self, path):
        if os.path.isfile(path):
            subprocess.Popen(["explorer.exe", "/select,", os.path.normpath(path)])
        elif os.path.isdir(os.path.dirname(path)):
            os.startfile(os.path.dirname(path))

    def replace_stock(self, li, bi, si, path, query):
        with self._edit_lock:
            model = self._model()
            if not model or model["langs"][li]["blocks"][bi]["shots"][si]["path"] != path:
                raise ValueError("Клип уже изменился. Выбери его заново.")
            root = os.path.realpath(model["root"])
            if os.path.commonpath([root, os.path.realpath(path)]) != root or core.kind(path) != "video":
                raise ValueError("Выбери видео из папки проекта.")
            key = self.s["pexels_key"].strip()
            if not query.strip() or not key:
                raise ValueError("Укажи запрос и ключ Pexels на вкладке «Стоки».")
            avoid = [path]
            for i, lang in enumerate(model["langs"]):
                if i != li and bi < len(lang["blocks"]) and si < len(lang["blocks"][bi]["shots"]):
                    avoid.append(lang["blocks"][bi]["shots"][si]["path"])
                if i != li and any(sh["path"] == path for b in lang["blocks"] for sh in b["shots"]):
                    raise ValueError("У языков общий файл. Сначала сделай отдельную копию для каждого языка.")
            folder = os.path.dirname(path)
            ext = os.path.splitext(path)[1].lower()
            stats = dict(skipped=0, excluded=0, unfilled=0, stocks=0)
            messages = []

            def verify(tmp):
                info = core.probe(tmp)
                if not info.get("width") or info["duration"] <= 0:
                    raise ValueError("Pexels вернул повреждённое видео.")

            with tempfile.TemporaryDirectory(dir=folder, prefix="_pexels_") as work:
                tmp = os.path.join(work, "stock.mp4")
                stocks._fetch(query.strip(), [tmp], key, self.s["stock_min"], self.s["stock_max_w"],
                              self._excluded, stats, None, messages.append, avoid, verify)
                if not stats["stocks"]:
                    raise ValueError("Нет нового видео. Попробуй другой запрос. " + " ".join(messages[-2:]))
                if ext != ".mp4":
                    # Preserve the container and the exact path used by old edits.
                    converted = os.path.join(work, "converted" + ext)
                    codec = ["-c:v", "libvpx-vp9", "-deadline", "realtime"] if ext == ".webm" else ["-c:v", "copy"]
                    result = subprocess.run(["ffmpeg", "-v", "error", "-i", tmp, "-an", *codec, converted],
                                            capture_output=True, creationflags=core.NOWIN)
                    if result.returncode:
                        raise ValueError(f"Не удалось сохранить видео в {ext}. Исходник остался на месте.")
                    verify(converted)
                    tmp = converted
                os.replace(tmp, path)
            return self.thumbs([path])

    def stock_pick(self, what):
        if what == "story":
            d = self._dialog(webview.FileDialog.OPEN, file_types=(tr("Нотбук", "Script", "Сценарій") + " (*.txt)", "Markdown (*.md)",
                                                                    tr("Все файлы", "All files", "Усі файли") + " (*.*)"))
        else:
            d = self._dialog(webview.FileDialog.FOLDER)
        if d and what in ("story", "materials", "out"):
            self.s["stock_" + what] = d[0]
            if what == "out" and os.path.isdir(d[0]):
                out = os.path.normpath(d[0])
                if os.path.basename(out).lower() != "stocks":
                    out = os.path.join(out, "Stocks")
                os.makedirs(out, exist_ok=True)
                self.s["root"] = out
            self._save()
        return self.state()

    def stock_set(self, key, value):
        if key in STOCK:
            self.s[key] = value
            self._save()

    def stock_run(self):
        s = self.s.copy()
        fields = {"stock_story": tr("нотбук", "script file", "файл сценарію"),
                  "stock_out": tr("папку для стоков", "download folder", "папку для відео"),
                  "pexels_key": tr("ключ Pexels", "Pexels API key", "API-ключ Pexels")}
        miss = [name for key, name in fields.items() if not s[key].strip()]
        if miss:
            raise ValueError(tr("Сначала укажи ", "Required fields — ", "Спершу вкажи ") + ", ".join(miss))
        stop = self._stop = threading.Event()
        out = os.path.normpath(s["stock_out"])
        if os.path.basename(out).lower() != "stocks":
            out = os.path.join(out, "Stocks")
        self._bg(lambda log: stocks.run(s["stock_story"], s["stock_materials"], out, s["pexels_key"].strip(),
                                        int(s["stock_langs"]), float(s["stock_min"]), int(s["stock_max_w"]), log, stop,
                                        self._excluded),
                 "onStocks")

    def stock_stop(self):
        if getattr(self, "_stop", None):
            self._stop.set()

    # ---------------- автоозвучка через Lumean API
    def lumean_set(self, key, value):
        if key in LUMEAN:
            self.s[key] = value
            self._save()

    def _lumean_slot(self, slot):
        slots = self.s.setdefault("lumean_slots", [])
        if not isinstance(slot, int) or not 0 <= slot < 12:
            raise ValueError("Invalid Lumean slot")
        while len(slots) <= slot:
            slots.append({"text_path": "", "template_id": "", "template_name": ""})
        return slots[slot]

    def lumean_import_text(self, slot, name, text):
        import hashlib
        item = self._lumean_slot(slot)
        name = os.path.basename(name)
        if not name.lower().endswith((".txt", ".md")) or not text.strip():
            raise ValueError("Перетащи непустой файл TXT или MD.")
        folder = os.path.join(HERE, "_scripts", str(slot), hashlib.sha256(text.encode()).hexdigest()[:16])
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        item["text_path"] = path
        self._save()
        return self.state()

    def lumean_pick_text(self, slot):
        d = self._dialog(webview.FileDialog.OPEN, file_types=(tr("Текст озвучки", "Voiceover script", "Текст озвучення") + " (*.txt)", "Markdown (*.md)",
                                                                tr("Все файлы", "All files", "Усі файли") + " (*.*)"))
        if d:
            self._lumean_slot(slot)["text_path"] = d[0]
            self._save()
        return self.state()

    def lumean_clear_text(self, slot):
        self._lumean_slot(slot)["text_path"] = ""
        self._save()
        return self.state()

    def lumean_pick_out(self):
        d = self._dialog(webview.FileDialog.FOLDER)
        if d:
            self.s["lumean_out"] = d[0]
            self._save()
        return self.state()

    def lumean_templates(self):
        return _voice_module().templates(self.s.get("lumean_key", ""))

    def lumean_estimate(self, items):
        return _voice_module().estimate_batch(self.s.get("lumean_key", ""), items)

    def lumean_run(self, items):
        key = self.s.get("lumean_key", "").strip()
        out_dir = self.s.get("lumean_out", "").strip()
        if not key:
            raise ValueError(tr("Укажи API-ключ Lumean", "Enter your Lumean API key", "Вкажи API-ключ Lumean"))
        if not out_dir:
            d = self._dialog(webview.FileDialog.FOLDER)
            if not d:
                return False
            out_dir = self.s["lumean_out"] = d[0]
            self._save()
        stop = self._lumean_stop = threading.Event()

        def job(log):
            res = _voice_module().generate_batch(key, items, out_dir, log, stop)
            folders = res.get("voice_folders") or {}
            if folders:
                slots = self.s.setdefault("voice_slots", [])
                for k, folder in folders.items():
                    slot = int(k)
                    if 0 <= slot < 12:
                        while len(slots) <= slot:
                            slots.append("")
                        slots[slot] = folder
                self._save()
            return res

        self._bg(job, "onLumean")
        return True

    def lumean_download(self, items):
        key = self.s.get("lumean_key", "").strip()
        out_dir = self.s.get("lumean_out", "").strip()
        if not key:
            raise ValueError(tr("Укажи API-ключ Lumean", "Enter your Lumean API key", "Вкажи API-ключ Lumean"))
        if not out_dir:
            d = self._dialog(webview.FileDialog.FOLDER)
            if not d:
                return False
            out_dir = self.s["lumean_out"] = d[0]
            self._save()
        stop = self._lumean_stop = threading.Event()

        def job(log):
            res = _voice_module().download_recent(key, items or [], out_dir, log, stop)
            folders = res.get("voice_folders") or {}
            if folders:
                slots = self.s.setdefault("voice_slots", [])
                for k, folder in folders.items():
                    slot = int(k)
                    if 0 <= slot < 12:
                        while len(slots) <= slot:
                            slots.append("")
                        slots[slot] = folder
                self._save()
            return res

        self._bg(job, "onLumean")
        return True

    def lumean_stop(self):
        if getattr(self, "_lumean_stop", None):
            self._lumean_stop.set()

    def lumean_resplit(self, items):
        pairs = []
        vslots = self.s.get("voice_slots") or []
        for it in items or []:
            slot = int(it.get("slot", 0))
            text_path = it.get("text_path") or ""
            voice_dir = vslots[slot] if 0 <= slot < len(vslots) else ""
            if text_path and voice_dir and os.path.isdir(voice_dir):
                pairs.append({"slot": slot, "label": it.get("label") or str(slot + 1),
                              "text_path": text_path, "voice_dir": voice_dir})
        if not pairs:
            raise ValueError(tr("Прикрепи текст и подключи папку озвучки хотя бы для одного языка",
                                "Attach a script and voice-over folder for at least one language",
                                "Прикріпи текст і підключи папку озвучення хоча б для однієї мови"))
        stop = self._lumean_stop = threading.Event()
        def split(log):
            result = _voice_module().resplit_batch(pairs, log, stop)
            for row in result["done"]:
                if vslots[row["slot"]] == row["original"]:
                    vslots[row["slot"]] = row["voice_dir"]
            self._save()
            return result
        self._bg(split, "onLumeanResplit")
        return True

    def use_root(self, path):
        """Скачанное — сразу в «Сборку»."""
        if os.path.isdir(path):
            self.s["root"] = path
            self._save()
        return self.state()

    # ---------------- таймлайн: модель монтажа живёт в <папка>/_premiere/edit.json
    def _model(self):
        root = self.s["root"]
        if not root:
            return None
        try:
            with open(os.path.join(root, "_premiere", "edit.json"), encoding="utf-8") as f:
                m = json.load(f)
            return m if isinstance(m, dict) and m.get("root") == root and m.get("langs") else None
        except (OSError, ValueError):
            return None

    def _music(self):
        return [p for p in self.s["music"] if os.path.isfile(p)]

    def _fx(self):
        return {p["name"]: p for p in core.presets(PRESETS)}

    def _fx_names(self):
        """Пресеты в порядке из вкладки «Переходы» (новые — в конец)."""
        names, order = list(self._fx()), list(self.s.get("fx_order") or [])
        return [n for n in order if n in names] + [n for n in names if n not in order]

    def edit(self, model, li):
        """Сохранить правку и вернуть раскладку языка li для таймлайна."""
        with self._edit_lock:
            root = model["root"]
            if not root or root != self.s["root"]:
                raise ValueError(tr("Папка проекта изменилась. Монтаж не перезаписан.",
                                    "The project folder changed. The edit was not overwritten.",
                                    "Папка проєкту змінилася. Монтаж не перезаписано."))
            layout = core.layout(model["langs"][li], li, self._music(), self._fx(), self.s)
            path = os.path.join(root, "_premiere", "edit.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _save_json(path, model)
            return layout

    def layout_lang(self, model, li):
        """Посчитать раскладку языка li без перезаписи edit.json (для предзагрузки в фоне)."""
        with self._edit_lock:
            root = model["root"]
            if not root or root != self.s["root"]:
                return None
            return core.layout(model["langs"][li], li, self._music(), self._fx(), self.s)

    def thumbs(self, paths):
        out = {}
        for p in paths:
            try:
                with open(core.thumb(p, self.s["root"]), "rb") as f:
                    out[p] = "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()
            except Exception:  # noqa: BLE001 — нет превью, клип всё равно покажем
                pass
        return out

    def stop_proxies(self, generation=None):
        """Номер запроса защищает новую очередь от запоздалого нажатия «Стоп»."""
        with self._pxlock:
            if generation is not None and generation < self._pxgen:
                return
            if generation is not None:
                self._pxgen = generation
            self._pxstop.set()
            # Дождаться выхода FFmpeg и удаления .part даже при закрытии окна.
            with PXLOCK:
                pass

    def proxies(self, paths, q, generation=None):
        """Прокси для превью с качеством 1/q: готовые отдаём сразу, недостающие делаем в фоне и шлём в окно onProxy()."""
        with self._pxlock:
            gen = generation if generation is not None else self._pxgen + 1
            if gen <= self._pxgen:
                return {}
            self._pxstop.set()
            self._pxgen = gen
            stop = self._pxstop = threading.Event()
        q = int(q)
        if q <= 1:
            return {}
        h, root = {2: 540, 3: 360}.get(q, 270), self.s["root"]
        ready, todo = {}, []
        overlays = [p["overlay"] for p in core.presets(PRESETS) if p["overlay"]]
        for p in dict.fromkeys([*paths, *overlays]):
            out = core.proxy_path(p, root, h)
            if stop.is_set():
                return {}
            if os.path.isfile(p) and os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(p):
                ready[p] = out
            else:
                todo.append(p)

        def run():
            w = webview.windows[0]
            for i, p in enumerate(todo):
                if stop.is_set():
                    return
                try:
                    with PXLOCK:
                        result = {p: core.proxy(p, root, h, stop)}
                except core.ExportCancelled:
                    return
                except Exception:  # noqa: BLE001 — нет прокси, превью возьмёт исходник
                    traceback.print_exc()
                    result = {}
                if stop.is_set():
                    return
                w.evaluate_js(f"onProxy({json.dumps(result, ensure_ascii=False)}, {i + 1}, {len(todo)}, {gen})")
        if todo:
            threading.Thread(target=run, daemon=True).start()
        return {"ready": ready, "todo": len(todo)}

    def pick_root(self):
        d = self._dialog(webview.FileDialog.FOLDER)
        return self.use_root(d[0]) if d else self.state()

    def _set_voice(self, slot, folder):
        # Пропуски сохраняются, чтобы при отвязке польского испанский оставался вторым.
        slots = self.s.setdefault("voice_slots", [])
        if not isinstance(slot, int) or not 0 <= slot < max(3, len(slots)):
            raise ValueError("Invalid voice slot")
        slots.extend([""] * (slot + 1 - len(slots)))
        slots[slot] = folder
        self._save()
        return self.state()

    def pick_voice(self, slot):
        d = self._dialog(webview.FileDialog.FOLDER)
        return self._set_voice(slot, d[0]) if d else self.state()

    def clear_voice(self, slot):
        return self._set_voice(slot, "")

    def pick_music(self):
        d = self._dialog(webview.FileDialog.FOLDER)
        if d:
            self.s["music_dir"] = d[0]
            self.s["music"] = sorted((e.path for e in os.scandir(d[0]) if e.is_file() and core.kind(e.path) == "audio"),
                                     key=lambda p: core.nkey(os.path.basename(p)))
            self._save()
        return self.state()

    def shuffle(self):
        tags = dict(self.s["music_tags"])
        for i, path in enumerate(self._music()):
            tags.setdefault(path, i // 3)
        self.s["music_tags"] = tags
        random.shuffle(self.s["music"])
        self._save()
        return self.state()

    def import_preset(self):
        types = tr("Звук и видео", "Audio and video", "Аудіо та відео") + " (*.wav;*.mp3;*.m4a;*.aac;*.flac;*.ogg;*.mp4;*.mov;*.webm;*.mkv)"
        files = self._dialog(webview.FileDialog.OPEN, allow_multiple=True,
                             file_types=(types, tr("Все файлы", "All files", "Усі файли") + " (*.*)"))
        media = [f for f in files if core.kind(f) in ("audio", "video")]
        sounds = [f for f in media if core.kind(f) == "audio"]
        # 1 звук + 1 видео = один пресет; иначе каждый файл — свой пресет (видео со звуком внутри — готовый переход)
        groups = [media] if len(sounds) == 1 and len(media) == 2 else [[f] for f in media]
        for g in groups:
            name = re.sub(r'[<>:"/\\|?*]', "_", os.path.splitext(os.path.basename(g[0]))[0])
            d, k = os.path.join(PRESETS, name), 2
            while os.path.exists(d):
                d, k = os.path.join(PRESETS, f"{name} {k}"), k + 1
            os.makedirs(d)
            for f in g:
                shutil.copy2(f, d)
        st = self.state()
        if files and not groups:
            st["msg"] = tr("Выбери аудио (WAV, MP3…) или видео (MP4, MOV…)",
                           "Choose an audio file (WAV, MP3…) or video (MP4, MOV…)",
                           "Вибери аудіо (WAV, MP3…) або відео (MP4, MOV…)")
        elif groups:
            st["msg"] = tr("Добавлено пресетов", "Presets added", "Додано пресетів") + f" — {len(groups)}"
        return st

    def set_cut(self, name, seconds):
        core.set_preset(PRESETS, name, "cut", seconds)
        return self.state()

    def set_fx_db(self, name, db):
        """Своя громкость пресета (dB) — добавляется к общей громкости переходов."""
        core.set_preset(PRESETS, name, "db", max(-60.0, min(30.0, float(db))))

    def delete_preset(self, name):
        d = os.path.join(PRESETS, name)
        if os.path.dirname(os.path.abspath(d)) == os.path.abspath(PRESETS) and os.path.isdir(d):
            shutil.rmtree(d)
        return self.state()

    def set(self, key, value):
        if key == "theme" and value not in ("light", "dark", "system"):
            return
        if key == "language":
            if value not in ("ru", "en", "uk"):
                return
            core.LANGUAGE = value
            if webview.windows:
                webview.windows[0].set_title(tr("Яйцеслоп", "Yaitseslop", "Яйцеслоп"))
        if key in core.DEFAULTS:
            self.s[key] = value
            self._save()

    def open_path(self, path):
        os.startfile(path)

    def _bg(self, job, done):
        w = webview.windows[0]
        log = lambda m: w.evaluate_js(f"onLog({json.dumps(m)})")

        def run():
            try:
                res = job(log)
                w.evaluate_js(f"{done}({json.dumps(res, ensure_ascii=False)})")
            except core.LumeanCancelled:
                w.evaluate_js(f"{done}({{cancelled:true}})")
            except Exception as e:  # noqa: BLE001 — показываем в окне, а не молча
                traceback.print_exc()
                message = str(e).strip() or type(e).__name__
                path = getattr(e, "path", None) or getattr(e, "filename", None)
                w.evaluate_js(f"onFail({json.dumps(message)}, {json.dumps(path)})")
        threading.Thread(target=run, daemon=True).start()

    # ---------------- автообновление с GitHub
    def check_update(self, manual=False):
        try:
            result = update.check() if manual or update.installed() else None
            self._upd = result if update.installed() else None
            return result
        except Exception:  # noqa: BLE001 — нет интернета / GitHub недоступен: просто молчим
            self._upd = None
            if manual:
                raise RuntimeError("GitHub недоступен. Проверь интернет и повтори проверку.")
        return self._upd

    def do_update(self):
        def job(log):
            log(tr("Скачиваю версию", "Downloading version", "Завантажую версію") + f" {self._upd['version']}…")
            update.install(self._upd)
            return self._upd["version"]
        self._bg(job, "onUpdated")

    def rollback(self, target):
        update.rollback(target)
        return update.version()

    def update_log(self, refresh=False):
        return update.changelog(bool(refresh))

    def restart_app(self):
        update.restart()
        webview.windows[0].destroy()

    def analyze(self):
        root = self.s["root"]
        voices = self.s.get("voice_slots", self.s["voices"]).copy()
        bindings = self._voice_bindings

        def job(log):
            core.check_music(self._music(), self.s, max(3, len(core.scan(root, voices))))
            m = core.analyze(root, self._fx_names(), log, voices, self.s["fx_mode"])
            # Закрепляем теги за файлами, чтобы удаление одного трека не сдвигало остальные языки.
            tags = dict(self.s["music_tags"])
            for index, path in enumerate(self._music()):
                tags.setdefault(path, index // 3)
            self.s["music_tags"] = tags
            self._save()
            self.edit(m, 0)
            # Плееру нужны папки уже собранного проекта даже после выбора новой озвучки.
            # Старые версии при откате тоже читают привязки по полному пути.
            saved = self.s["voices"].copy()
            for path, folder in bindings.items():
                if folder:
                    saved[path] = folder
                else:
                    saved.pop(path, None)
            if saved != self.s["voices"]:
                self.s["voices"] = saved
                self._save()
            return m
        self._bg(job, "onModel")

    def export(self, model):
        stop = self._export_stop = threading.Event()
        settings = self.s.copy()
        win = webview.windows[0]

        def job(log):
            self.edit(model, 0)
            try:
                paths = core.export(model, self._music(), self._fx(), settings, log, stop,
                                    lambda i, n: win.evaluate_js(f"onExportProgress({i}, {n})"))
            except core.ExportCancelled:
                return {"cancelled": True}
            return {"paths": paths, "dir": os.path.join(model["root"], "_premiere")}
        self._bg(job, "onDone")

    def export_stop(self):
        if getattr(self, "_export_stop", None):
            self._export_stop.set()

    def diag(self, model, li):
        """Тестовые XML по одной фиче в _premiere/проверка — чтобы понять, что не открывает Premiere."""
        d = core.diag(model, li, self._music(), self._fx(), self.s)
        os.startfile(d)
        return d


if __name__ == "__main__":
    os.makedirs(PRESETS, exist_ok=True)
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Yaitseslop.App")
    api = Api()
    win = webview.create_window(tr("Яйцеслоп", "Yaitseslop", "Яйцеслоп"), os.path.join(HERE, "ui", "index.html"), js_api=api,
                                width=1280, height=820, min_size=(900, 600), maximized=True)
    if os.name == "nt":
        win.events.shown += taskbar_icon
    win.events.closing += lambda: api.stop_proxies()
    webview.start()
