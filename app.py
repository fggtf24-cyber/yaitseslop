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
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import webview

import core
import stocks
import update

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
MIME = {".mov": "video/mp4", ".m4v": "video/mp4", ".mkv": "video/webm"}  # WebView2 играет h264 из .mov как mp4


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
    s = {**core.DEFAULTS, "root": "", "music_dir": "", "music": [], "voices": {}, **STOCK}
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    if "music_level" in s:  # до 1.1 громкость музыки была в % — переводим в dB
        lv = float(s.pop("music_level") or 0)
        s.setdefault("music_db", round(20 * math.log10(lv / 100), 1) if lv > 0 else -60.0)
    return s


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
        self._upd = None
        self.media = f"http://127.0.0.1:{media_server(self._allowed)}/m?k={TOKEN}&p="

    def _allowed(self, p):
        """Плееру можно только файлы из папки проекта, музыки и пресетов."""
        rp = os.path.normcase(os.path.realpath(p))
        return os.path.isfile(rp) and any(
            rp.startswith(os.path.normcase(os.path.realpath(d)) + os.sep)
            for d in (self.s["root"], self.s["music_dir"], PRESETS, *self.s["voices"].values()) if d)

    def _save(self):
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(self.s, f, ensure_ascii=False, indent=1)

    def _dialog(self, kind, **kw):
        r = webview.windows[0].create_file_dialog(kind, **kw)
        return list(r) if r else []

    def state(self):
        langs = []
        if self.s["root"] and os.path.isdir(self.s["root"]):
            for l in core.scan(self.s["root"], self.s["voices"]):
                items = [p for ch in l["chapters"] for p in ch["items"]]
                voices = sum(1 for ch in l["chapters"] if ch["voice"])
                langs.append({"name": l["name"], "path": l["path"], "chapters": len(l["chapters"]),
                              "voice_dir": l["voice_dir"], "mismatch": bool(l.get("voice_mismatch")),
                              "videos": sum(core.kind(p) == "video" for p in items),
                              "photos": sum(core.kind(p) == "image" for p in items),
                              "voice": "весь язык" if l["voice"] else f"{voices}/{len(l['chapters'])} глав" if voices else ""})
        music = [p for p in self.s["music"] if os.path.isfile(p)]
        root_audio = bool(self.s["root"]) and os.path.isdir(self.s["root"]) and any(
            e.is_file() and core.kind(e.path) == "audio" for e in os.scandir(self.s["root"]))
        return {"settings": {k: self.s[k] for k in core.DEFAULTS}, "root": self.s["root"], "langs": langs, "root_audio": root_audio,
                "music_dir": self.s["music_dir"], "music": [os.path.basename(p) for p in music],
                "presets": [{"name": p["name"], "overlay": bool(p["overlay"]),
                             "sound": "из видео" if p["sound"] and p["sound"] == p["overlay"] else os.path.basename(p["sound"] or "—"),
                             "media": p["overlay"] or p["sound"], "snd": p["sound"], "video": bool(p["overlay"]), "dur": p["dur"], "cut": p["cut"], "db": p["db"]}
                            for p in sorted(core.presets(PRESETS), key=lambda p: self._fx_names().index(p["name"]))],
                "model": self._model(), "media": self.media, "stock": {k: self.s[k] for k in STOCK},
                "version": update.version(), "updatable": update.installed()}

    # ---------------- стоки по нотбуку
    def stock_pick(self, what):
        if what == "story":
            d = self._dialog(webview.FileDialog.OPEN, file_types=("Нотбук (*.txt;*.md)", "Все файлы (*.*)"))
        else:
            d = self._dialog(webview.FileDialog.FOLDER)
        if d and what in ("story", "materials", "out"):
            self.s["stock_" + what] = d[0]
            self._save()
        return self.state()

    def stock_set(self, key, value):
        if key in STOCK:
            self.s[key] = value
            self._save()

    def stock_run(self):
        s = self.s
        miss = [n for n, k in (("нотбук", "stock_story"), ("папку для стоков", "stock_out"), ("ключ Pexels", "pexels_key")) if not s[k]]
        if miss:
            raise ValueError("Сначала укажи " + ", ".join(miss))
        self._stop = threading.Event()
        self._bg(lambda log: stocks.run(s["stock_story"], s["stock_materials"], s["stock_out"], s["pexels_key"].strip(),
                                        int(s["stock_langs"]), float(s["stock_min"]), int(s["stock_max_w"]), log, self._stop),
                 "onStocks")

    def stock_stop(self):
        if getattr(self, "_stop", None):
            self._stop.set()

    def use_root(self, path):
        """Скачанное — сразу в «Сборку»."""
        if os.path.isdir(path):
            self.s["root"] = path
            self._save()
        return self.state()

    # ---------------- таймлайн: модель монтажа живёт в <папка>/_premiere/edit.json
    def _edit_path(self):
        return os.path.join(self.s["root"], "_premiere", "edit.json")

    def _model(self):
        try:
            with open(self._edit_path(), encoding="utf-8") as f:
                m = json.load(f)
            return m if m.get("root") == self.s["root"] else None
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
        os.makedirs(os.path.dirname(self._edit_path()), exist_ok=True)
        with open(self._edit_path(), "w", encoding="utf-8") as f:
            json.dump(model, f, ensure_ascii=False)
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

    def proxies(self, paths, q):
        """Прокси для превью с качеством 1/q: готовые отдаём сразу, недостающие делаем в фоне и шлём в окно onProxy()."""
        self._pxgen = getattr(self, "_pxgen", 0) + 1
        q = int(q)
        if q <= 1:
            return {}
        gen, h, root = self._pxgen, {2: 540, 3: 360}.get(q, 270), self.s["root"]
        ready, todo = {}, []
        overlays = [p["overlay"] for p in core.presets(PRESETS) if p["overlay"]]
        for p in dict.fromkeys([*paths, *overlays]):
            out = core.proxy_path(p, root, h)
            if os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(p):
                ready[p] = out
            else:
                todo.append(p)

        def run():
            w = webview.windows[0]
            for i, p in enumerate(todo):
                if gen != self._pxgen:  # качество переключили — эта очередь больше не нужна
                    return
                try:
                    with PXLOCK:  # по одному ffmpeg: старая очередь доделывает свой файл, новая ждёт
                        out = core.proxy(p, root, h)
                    w.evaluate_js(f"onProxy({json.dumps({p: out}, ensure_ascii=False)}, {i + 1}, {len(todo)})")
                except Exception:  # noqa: BLE001 — нет прокси, превью возьмёт исходник
                    traceback.print_exc()
                    w.evaluate_js(f"onProxy({{}}, {i + 1}, {len(todo)})")
        if todo:
            threading.Thread(target=run, daemon=True).start()
        return {"ready": ready, "todo": len(todo)}

    def pick_root(self):
        d = self._dialog(webview.FileDialog.FOLDER)
        if d:
            self.s["root"] = d[0]
            self._save()
        return self.state()

    def pick_voice(self, lang_path):
        """Папка с озвучкой для языка (001.mp3, 002.mp3… по главам)."""
        d = self._dialog(webview.FileDialog.FOLDER)
        if d:
            self.s["voices"][lang_path] = d[0]
            self._save()
        return self.state()

    def clear_voice(self, lang_path):
        self.s["voices"].pop(lang_path, None)
        self._save()
        return self.state()

    def pick_music(self):
        d = self._dialog(webview.FileDialog.FOLDER)
        if d:
            self.s["music_dir"] = d[0]
            self.s["music"] = sorted((e.path for e in os.scandir(d[0]) if e.is_file() and core.kind(e.path) == "audio"),
                                     key=lambda p: core.nkey(os.path.basename(p)))
            self._save()
        return self.state()

    def shuffle(self):
        random.shuffle(self.s["music"])
        self._save()
        return self.state()

    def import_preset(self):
        files = self._dialog(webview.FileDialog.OPEN, allow_multiple=True,
                             file_types=("Звук и видео (*.wav;*.mp3;*.m4a;*.aac;*.flac;*.ogg;*.mp4;*.mov;*.webm;*.mkv)", "Все файлы (*.*)"))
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
            st["msg"] = "Не взял ни одного файла: нужен звук (wav, mp3…) или видео (mp4, mov…)"
        elif groups:
            st["msg"] = f"Добавлено пресетов: {len(groups)}"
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
            except Exception as e:  # noqa: BLE001 — показываем в окне, а не молча
                traceback.print_exc()
                w.evaluate_js(f"onFail({json.dumps(str(e))})")
        threading.Thread(target=run, daemon=True).start()

    # ---------------- автообновление с GitHub
    def check_update(self):
        try:
            self._upd = update.check() if update.installed() else None
        except Exception:  # noqa: BLE001 — нет интернета / GitHub недоступен: просто молчим
            self._upd = None
        return self._upd

    def do_update(self):
        def job(log):
            log(f"Скачиваю версию {self._upd['version']}…")
            update.install(self._upd)
            return self._upd["version"]
        self._bg(job, "onUpdated")

    def restart_app(self):
        update.restart()
        webview.windows[0].destroy()

    def analyze(self):
        def job(log):
            m = core.analyze(self.s["root"], self._fx_names(), log, self.s["voices"], self.s["fx_mode"])
            self.edit(m, 0)
            return m
        self._bg(job, "onModel")

    def export(self, model):
        def job(log):
            self.edit(model, 0)
            return {"paths": core.export(model, self._music(), self._fx(), self.s, log),
                    "dir": os.path.join(model["root"], "_premiere")}
        self._bg(job, "onDone")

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
    win = webview.create_window("Яйцеслоп", os.path.join(HERE, "ui", "index.html"), js_api=Api(),
                                width=1280, height=820, min_size=(900, 600))
    if os.name == "nt":
        win.events.shown += taskbar_icon
    webview.start()
