"""Сборка таймлайна из папок «язык/глава/1.mp4, 2.jpg…» и экспорт в Premiere (FCP7 XML / xmeml v5)."""
from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import random
import re
import subprocess
import tempfile
from fractions import Fraction
from urllib.parse import quote
from xml.sax.saxutils import escape

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

VIDEO = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
IMAGE = {".jpg", ".jpeg", ".jfif", ".png", ".webp", ".avif", ".bmp", ".tif", ".tiff"}
AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
W, H = 1920, 1080
NOWIN = 0x08000000 if os.name == "nt" else 0  # ffprobe без мигающих консолей

DEFAULTS = {
    "bg_start": 100, "bg_end": 110,
    "crossfade_sec": 2.0, "music_tags": {}, "audio_levels": {},
    "paragraph_mode": True,
    "theme": "system",
    "language": "ru",
    "fps": 25,
    "photo_pct": 85,       # длина фото в % от средней длины стока в главе (0 — держать photo_sec)
    "photo_sec": 5.0,      # длина фото, если в главе нет стоков (или photo_pct = 0)
    "photo_start": 50,     # наезд на фото: размер на первом ключе, % от кадра (фото вписано в кадр целиком = 100)
    "photo_end": 105,      # … и на последнем — чуть вылезает за кадр
    "fade_sec": 2.0,
    "blur": 40,            # радиус блюра фона
    "premiere_fullhd": False,
    "darken": 45,          # затемнение фона, %
    "shadow": 60,          # непрозрачность тени, %
    "shadow_dist": 22,     # длина тени (сдвиг от фото), px в Full HD
    "shadow_angle": 56,    # куда падает тень, градусы: 0 — вправо, 90 — вниз
    "shadow_blur": 22,     # размытие тени, px
    "fx_mode": "random",   # переходы на склейках: random — случайно без повторов подряд, order — по порядку из вкладки
    "fx_order": [],        # порядок пресетов для режима order (перетаскивается во вкладке «Переходы»)
    "voice_db": 0.0,       # громкость озвучки, dB (как Audio Levels в Premiere)
    "music_db": -14.0,     # музыка подложкой
    "sfx_db": 0.0,         # звуки переходов
    "preview_q": 1,        # качество превью: 1 — исходники, 2/3/4 — прокси ½, ⅓, ¼ (как в After Effects)
    "keys": {},            # свои горячие клавиши {действие: ["Ctrl+Z", …]}; пусто — как в Premiere
}


LANGUAGE = "ru"


def tr(ru: str, en: str, uk: str) -> str:
    """Язык окна и сообщений фоновых задач, независимо от языка озвучки."""
    return en if LANGUAGE == "en" else uk if LANGUAGE == "uk" else ru


def nkey(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def kind(path: str) -> str | None:
    e = os.path.splitext(path)[1].lower()
    return "video" if e in VIDEO else "image" if e in IMAGE else "audio" if e in AUDIO else None


def probe(path: str) -> dict:
    # В одной и той же папке нередко заменяют 1.mp4. Не оставляем за новым файлом длину и размер старого.
    st = os.stat(path)
    return _probe(os.fspath(path), st.st_mtime_ns, st.st_size)


def _number(value, default=0.0):
    try:
        return float(Fraction(str(value).replace(":", "/")))
    except (ValueError, ZeroDivisionError, OverflowError):
        return default


def _stream_duration(stream: dict) -> float:
    duration = _number(stream.get("duration_ts")) * _number(stream.get("time_base")) or _number(stream.get("duration"))
    if duration > 0:
        return duration
    # У Matroska/WebM вместо duration в потоке бывает только тег DURATION в формате чч:мм:сс.нс.
    tags = stream.get("tags", {})
    parts = (tags.get("DURATION") or tags.get("duration") or "").split(":")
    if len(parts) == 3:
        return max(0, sum(_number(t) * k for t, k in zip(parts, (3600, 60, 1))) - _number(stream.get("start_time")))
    return 0


@functools.lru_cache(maxsize=8192)
def _probe(path: str, mtime_ns: int, size: int) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,codec_name,width,height,channels,sample_rate,duration,duration_ts,time_base,"
         "avg_frame_rate,r_frame_rate,nb_frames,sample_aspect_ratio,pix_fmt,start_time:stream_disposition=attached_pic:"
         "stream_tags=rotate,duration:stream_side_data=rotation",
         "-of", "json", path], capture_output=True, creationflags=NOWIN)
    if out.returncode:
        msg = tr("ffprobe не открыл", "ffprobe could not open", "ffprobe не вдалося відкрити")
        raise RuntimeError(f"{msg} {path}: {out.stderr.decode('utf-8', 'replace').strip()}")
    j = json.loads(out.stdout)
    info = {"path": path, "duration": _number(j.get("format", {}).get("duration"))}
    for s in j.get("streams", []):
        if s.get("codec_type") == "video" and "width" not in info and not s.get("disposition", {}).get("attached_pic"):
            w, h = s.get("width") or W, s.get("height") or H
            rot = abs(int(float((s.get("tags") or {}).get("rotate")
                                or next((d.get("rotation") for d in s.get("side_data_list") or [] if "rotation" in d), 0))))
            info["width"], info["height"] = (h, w) if rot % 180 == 90 else (w, h)
            sar = _number(s.get("sample_aspect_ratio"), 1) or 1
            info.update(rotation=rot % 360, sar=sar, codec=s.get("codec_name"), pix_fmt=s.get("pix_fmt"),
                        frames=int(_number(s.get("nb_frames"))), fps=_number(s.get("avg_frame_rate")),
                        nominal_fps=_number(s.get("r_frame_rate")))
            # В контейнере звуковой хвост может быть длиннее картинки. Сток заканчивается по видеопотоку.
            duration = _stream_duration(s)
            if duration <= 0 and info["fps"] > 0:
                duration = info["frames"] / info["fps"]
            if duration > 0:
                info["duration"] = duration
        if s.get("codec_type") == "audio" and "channels" not in info:
            info["channels"], info["sample_rate"] = s.get("channels") or 2, int(s.get("sample_rate") or 48000)
            info["audio_duration"] = _stream_duration(s)
    return info


# ------------------------------------------------------------------ сканирование
def skip_voice(name: str) -> bool:
    """result.mp3 — склейка всех глав из сервиса озвучки, её не берём: главы идут отдельными файлами."""
    return os.path.splitext(name)[0].lower() == "result"


def scan_lang(path: str) -> dict:
    lang = {"name": os.path.basename(path), "path": path, "voice": None, "voice_dir": None, "chapters": []}
    for e in sorted(os.scandir(path), key=lambda e: nkey(e.name)):
        if e.is_file() and kind(e.path) == "audio" and not lang["voice"] and not skip_voice(e.name):
            lang["voice"] = e.path
        elif e.is_dir() and not e.name.startswith("_"):
            ch = {"name": e.name, "voice": None, "items": []}
            for f in sorted(os.scandir(e.path), key=lambda f: nkey(f.name)):
                k = kind(f.path) if f.is_file() else None
                stem = os.path.splitext(f.name)[0]
                if f.is_file() and stem.isdigit() and k != "audio" and not f.name.endswith(".part"):
                    ch["items"].append(f.path)
                elif k == "audio" and not stem.isdigit() and not ch["voice"]:
                    ch["voice"] = f.path
            if ch["items"]:
                lang["chapters"].append(ch)
    return lang


def apply_voice_dir(lang: dict, folder: str) -> None:
    """Озвучка из отдельной папки: 001.mp3, 002.mp3… — по главам по порядку; без номерных — один файл на весь язык; result.* не берём."""
    files = sorted((e.path for e in os.scandir(folder) if e.is_file() and kind(e.path) == "audio" and not skip_voice(e.name)),
                   key=lambda p: nkey(os.path.basename(p)))
    numbered = [p for p in files if os.path.splitext(os.path.basename(p))[0].isdigit()]
    lang["voice_dir"] = folder
    if numbered:
        lang["voice"] = None
        for ch, p in zip(lang["chapters"], numbered):
            ch["voice"] = p
        lang["voice_mismatch"] = len(numbered) != len(lang["chapters"])
    elif files:
        lang["voice"] = files[0]


def scan(root: str, voices: dict | list[str] | None = None) -> list[dict]:
    """[{name, path, voice, chapters: [{name, voice, items: [path]}]}]; язык/глава — папки, кадры — файлы с номером.
    voices: папки озвучки по порядку строк или старый словарь путей. Если root — сама папка языка, он и будет единственным языком."""
    langs = [scan_lang(d.path) for d in sorted(os.scandir(root), key=lambda d: nkey(d.name))
             if d.is_dir() and not d.name.startswith("_")]
    langs = [l for l in langs if l["chapters"]] or [l for l in [scan_lang(root)] if l["chapters"]]
    if isinstance(voices, list):
        voices = {l["path"]: folder for l, folder in zip(langs, voices)}
    for l in langs:
        folder = (voices or {}).get(l["path"])
        if folder and os.path.isdir(folder):
            apply_voice_dir(l, folder)
            l["name"] = os.path.basename(os.path.normpath(folder)).upper()  # секвенция и XML — по папке озвучки, капсом: пол → ПОЛ
    seen = {}
    for l in langs:  # две папки озвучки с одним именем — допишем папку языка, чтобы XML не затёрли друг друга
        seen[l["name"]] = seen.get(l["name"], 0) + 1
    for l in langs:
        if seen[l["name"]] > 1 and l["name"] != os.path.basename(l["path"]):
            l["name"] = f'{l["name"]} ({os.path.basename(l["path"])})'
    return langs


def presets(folder: str) -> list[dict]:
    """Пресет перехода = папка: звук и/или видео-оверлей. Нет отдельного звука — берётся звук из самого видео."""
    out = []
    if os.path.isdir(folder):
        for d in sorted((d for d in os.scandir(folder) if d.is_dir()), key=lambda d: nkey(d.name)):
            files = sorted(os.scandir(d.path), key=lambda f: nkey(f.name))
            snd = next((f.path for f in files if kind(f.path) == "audio"), None)
            ovl = next((f.path for f in files if kind(f.path) == "video"), None)
            if not snd and ovl and "channels" in probe(ovl):
                snd = ovl
            if snd or ovl:
                dur = probe(ovl or snd)["duration"]
                meta = _meta(d.path)  # кадр склейки (секунды от начала) и громкость (dB) из вкладки «Переходы»
                try:
                    cut = float(meta["cut"])
                except (KeyError, ValueError, TypeError):
                    cut = dur / 2  # не задан — склейка посередине перехода
                try:
                    db = float(meta.get("db", 0))
                except (ValueError, TypeError):
                    db = 0.0
                out.append({"name": d.name, "sound": snd, "overlay": ovl, "dur": dur, "cut": min(max(cut, 0.0), dur), "db": db})
    return out


def _meta(d: str) -> dict:
    try:
        with open(os.path.join(d, "preset.json"), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def set_preset(folder: str, name: str, key: str, value: float) -> None:
    """Сохранить cut или db пресета в его preset.json, не трогая остальное."""
    d = os.path.join(folder, name)
    if os.path.dirname(os.path.abspath(d)) != os.path.abspath(folder) or not os.path.isdir(d) or key not in ("cut", "db"):
        raise ValueError(tr("Пресет не найден", "Preset not found", "Пресет не знайдено"))
    m = _meta(d)
    m[key] = round(float(value), 4)
    with open(os.path.join(d, "preset.json"), "w", encoding="utf-8") as f:
        json.dump(m, f)


# ------------------------------------------------------------------ подгонка под озвучку
def fit(nat: list[float], is_video: list[bool], target: float | None, photo_sec: float,
        fixed: list[float | None] | None = None, pct: float | None = None) -> list[float]:
    """Длины клипов на таймлайне. Фото держат photo_sec, видео ускоряются/замедляются, чтобы закрыть озвучку.
    pct — длина фото в % от средней длины стока ПОСЛЕ подгонки (85 — чуть короче стоков); без стоков — photo_sec.
    fixed — длины, которые задали руками (сдвинули склейку): их держим, остальное подгоняем под остаток."""
    if fixed and any(fixed):
        if not target:
            return [f or n for f, n in zip(fixed, fit(nat, is_video, None, photo_sec, None, pct))]
        free = [i for i, f in enumerate(fixed) if not f]
        rest = target - sum(f for f in fixed if f)
        if not free or rest <= 0.04 * len(free):  # руками заняли всю озвучку — ужимаем всё поровну
            k = target / sum(f or n for f, n in zip(fixed, nat))
            return [(f or n) * k for f, n in zip(fixed, nat)]
        sub = iter(fit([nat[i] for i in free], [is_video[i] for i in free], rest, photo_sec, None, pct))
        return [f or next(sub) for f in fixed]
    nv, nph = is_video.count(True), is_video.count(False)
    if pct and nv and nph:
        k = pct / 100
        # средний сток = (озвучка − фото·nph) / nv, а фото = k · средний сток  →  фото = k · озвучка / (nv + k·nph)
        photo_sec = k * target / (nv + k * nph) if target else k * sum(n for n, iv in zip(nat, is_video) if iv) / nv
        nat = [n if iv else photo_sec for n, iv in zip(nat, is_video)]
    if not target:
        return nat
    v = sum(n for n, iv in zip(nat, is_video) if iv)
    rest = target - photo_sec * is_video.count(False)
    if v and v / 4 <= rest <= v * 4:
        f = rest / v
        return [n * f if iv else photo_sec for n, iv in zip(nat, is_video)]
    # ponytail: видео пришлось бы гнать быстрее 400% или медленнее 25% — тянем всё поровну, фото тоже
    f = target / sum(nat)
    return [n * f for n in nat]


# ------------------------------------------------------------------ фото: фон с блюром + фото с тенью
def read_photo(src: str) -> Image.Image:
    """Миниатюра и оба слоя в Premiere берут один и тот же кадр с учётом ориентации."""
    try:
        with Image.open(src) as im:
            mode = "RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB"
            return ImageOps.exif_transpose(im).convert(mode)
    except (OSError, ValueError, SyntaxError) as exc:
        hint = ""
        if os.path.splitext(src)[1].lower() == ".avif":
            from PIL import features
            if "avif" not in features.get_supported():
                hint = tr(" Нужен Pillow 11.3 или новее с поддержкой AVIF.",
                          " Install Pillow 11.3 or later with AVIF support.",
                          " Потрібен Pillow 11.3 або новіший із підтримкою AVIF.")
        msg = tr("Не удалось прочитать фото", "Could not read the image", "Не вдалося прочитати фото")
        raise RuntimeError(f"{msg} {src}.{hint} {exc}") from exc


def _on_black(img: Image.Image) -> Image.Image:
    """В превью за прозрачными пикселями — чёрный фон плеера."""
    if img.mode == "RGB":
        return img
    result = Image.new("RGB", img.size)
    result.paste(img, mask=img.getchannel("A"))
    return result


def render_photo(src: str, out_dir: str, s: dict) -> tuple[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, re.sub(r"[^\w.-]+", "_", os.path.relpath(src, os.path.dirname(os.path.dirname(os.path.dirname(src))))))
    bg_p, top_p = base + "_bg.jpg", base + "_top.png"
    tag = (f"{os.stat(src).st_mtime_ns}|v3|{s['blur']}|{s['darken']}|{s['shadow']}"
           f"|{s['shadow_dist']}|{s['shadow_angle']}|{s['shadow_blur']}")
    if os.path.isfile(bg_p) and os.path.isfile(top_p) and os.path.isfile(base + ".tag"):
        with open(base + ".tag") as cache:
            if cache.read() == tag:
                return bg_p, top_p
    img = read_photo(src)
    bg = _on_black(ImageOps.fit(img, (W, H), Image.LANCZOS)).filter(ImageFilter.GaussianBlur(s["blur"]))
    ImageEnhance.Brightness(bg).enhance(1 - s["darken"] / 100).save(bg_p, quality=92)
    # фото вписано в кадр на 100 % (масштаб наезда — ключами в Premiere); холст с запасом, чтобы тень не обрезалась краем
    ph = ImageOps.contain(img, (W, H), Image.LANCZOS)
    pad = int(float(s["shadow_dist"]) + 3 * float(s["shadow_blur"]) + 4)
    CW, CH = W + 2 * pad, H + 2 * pad
    x, y = (CW - ph.width) // 2, (CH - ph.height) // 2
    a = math.radians(float(s["shadow_angle"]))
    dx, dy = round(float(s["shadow_dist"]) * math.cos(a)), round(float(s["shadow_dist"]) * math.sin(a))
    shadow = Image.new("L", (CW, CH), 0)
    mask = ph.getchannel("A") if ph.mode == "RGBA" else None
    shadow.paste(int(255 * s["shadow"] / 100), (x + dx, y + dy, x + ph.width + dx, y + ph.height + dy), mask)
    top = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
    top.putalpha(shadow.filter(ImageFilter.GaussianBlur(max(0.0, float(s["shadow_blur"])))))
    if mask is None:
        top.paste(ph, (x, y))
    else:
        top.alpha_composite(ph, (x, y))
    top.save(top_p)
    with open(base + ".tag", "w") as cache:
        cache.write(tag)
    return bg_p, top_p


# ------------------------------------------------------------------ XML
def pathurl(path: str) -> str:
    # Premiere не декодирует %26 обратно в & (файл «теряется»), поэтому знаки, допустимые в именах Windows, оставляем как есть
    p = os.path.abspath(path).replace("\\", "/")
    safe = "/&'()!,;=+@$~[]{}"
    if len(p) > 1 and p[1] == ":":
        return "file://localhost/" + p[0] + "%3a" + quote(p[2:], safe=safe)
    return "file://localhost" + quote(p, safe=safe)


TICKS = 254016000000  # тиков Premiere в секунде
PP = ' authoringApp="PremierePro"'


def gain(db: float) -> float:
    """dB → линейное усиление для Audio Levels (1 = 0 dB, 3.98 = +12 dB)."""
    return min(3.98109, 10 ** (float(db) / 20))


class Xml:
    """FCP7 XML. Время на дорожке — в кадрах секвенции, точные границы источника — в pproTicks."""

    def __init__(self, fps: int, total: int):
        self.fps, self.total, self.ids, self.n = fps, total, {}, 0
        self.rate = f"<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>"

    def duration(self, info, still):
        return self.total if still else max(1, round(info["duration"] * self.fps))

    def file(self, path: str, info: dict, still: bool) -> str:
        if path in self.ids:
            return f'<file id="{self.ids[path]}"/>'
        self.ids[path] = fid = f"file-{len(self.ids) + 1}"
        media = ""
        if "width" in info:
            media += (f"<video><samplecharacteristics>{self.rate}<width>{info['width']}</width><height>{info['height']}</height>"
                      "<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></video>")
        if "channels" in info:
            media += (f"<audio><samplecharacteristics><depth>16</depth><samplerate>{info['sample_rate']}</samplerate>"
                      f"</samplecharacteristics><channelcount>{info['channels']}</channelcount></audio>")
        tc = f"<timecode><string>00:00:00:00</string><displayformat>NDF</displayformat>{self.rate}</timecode>"
        return (f'<file id="{fid}"><name>{escape(os.path.basename(path))}</name><pathurl>{escape(pathurl(path))}</pathurl>'
                f"{tc}{self.rate}<duration>{self.duration(info, still)}</duration><media>{media}</media></file>")

    def clip(self, path: str, info: dict, s: int, e: int, src_frames: float | None = None, fx: str = "",
             audio: tuple[int, bool] | None = None, still: bool = False, blend: str = "normal", name: str = "") -> str:
        """audio = (номер канала-источника, стерео-дорожка?); src_frames — сколько кадров исходника занято."""
        self.n += 1
        src = (e - s) if src_frames is None else src_frames
        if not still:
            src = min(src, info["duration"] * self.fps)
        ticks = f"<pproTicksIn>0</pproTicksIn><pproTicksOut>{round(src * TICKS / self.fps)}</pproTicksOut>"
        if audio:
            attr = f' premiereChannelType="{"stereo" if audio[1] else "mono"}"'
            tail = f"<sourcetrack><mediatype>audio</mediatype><trackindex>{audio[0]}</trackindex></sourcetrack>{fx}"
        else:
            attr, tail = "", f"<compositemode>{blend}</compositemode>{fx}"
        return (f'<clipitem id="clipitem-{self.n}"{attr}><name>{escape(name or os.path.basename(path))}</name><enabled>TRUE</enabled>'
                f"<duration>{self.duration(info, still)}</duration>{self.rate}"
                f"<start>{s}</start><end>{e}</end><in>0</in><out>{e - s}</out>{ticks}"
                f"{self.file(path, info, still)}{tail}</clipitem>")


def motion(scale: float | tuple[float, float], length: int = 0) -> str:
    """Basic Motion → Scale; кортеж = два линейных ключа (начало и конец клипа)."""
    if isinstance(scale, tuple) and length <= 1:
        scale = scale[0]
    if isinstance(scale, tuple):
        val = (f"<keyframe><when>0</when><value>{scale[0]:.2f}</value></keyframe>"
               f"<keyframe><when>{max(1, length - 1)}</when><value>{scale[1]:.2f}</value></keyframe>")
    else:
        val = f"<value>{scale:.2f}</value>"
    return ("<filter><effect><name>Basic Motion</name><effectid>basic</effectid><effectcategory>motion</effectcategory>"
            f"<effecttype>motion</effecttype><mediatype>video</mediatype><parameter{PP}><parameterid>scale</parameterid>"
            f"<name>Scale</name><valuemin>0</valuemin><valuemax>1000</valuemax>{val}</parameter></effect></filter>")


def speed(pct: float) -> str:
    return ("<filter><effect><name>Time Remap</name><effectid>timeremap</effectid><effectcategory>motion</effectcategory>"
            "<effecttype>motion</effecttype><mediatype>video</mediatype>"
            f"<parameter{PP}><parameterid>variablespeed</parameterid><name>variablespeed</name><valuemin>0</valuemin><valuemax>1</valuemax><value>0</value></parameter>"
            f"<parameter{PP}><parameterid>speed</parameterid><name>speed</name><valuemin>-100000</valuemin><valuemax>100000</valuemax><value>{pct:.4f}</value></parameter>"
            f"<parameter{PP}><parameterid>frameblending</parameterid><name>frameblending</name><value>FALSE</value></parameter>"
            "</effect></filter>")


def level(lin: float) -> str:
    return ("<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effectcategory>audiolevels</effectcategory>"
            f"<effecttype>audiolevels</effecttype><mediatype>audio</mediatype><parameter{PP}><parameterid>level</parameterid>"
            f"<name>Level</name><valuemin>0</valuemin><valuemax>3.98109</valuemax><value>{lin:.5f}</value></parameter></effect></filter>")


def cover(info: dict) -> float:
    w, h = info.get("width", W), info.get("height", H)
    if info.get("rotation", 0) % 180 == 90:
        h *= info.get("sar", 1)
    else:
        w *= info.get("sar", 1)
    return math.ceil(max(W / w, H / h) * 10000) / 100


class LumeanCancelled(Exception):
    pass


class ExportCancelled(Exception):
    pass


def _check_stop(stop):
    if stop is not None and stop.is_set():
        raise ExportCancelled()


def _encode(cmd, stop, message):
    """Прерываем только свой FFmpeg. Перед удалением временного файла ждём, пока он освободит файл."""
    _check_stop(stop)
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=NOWIN) as proc:
        while True:
            try:
                _, err = proc.communicate(timeout=.2 if stop is not None else None)
                break
            except subprocess.TimeoutExpired:
                if stop.is_set():
                    proc.kill()
                    proc.communicate()
                    raise ExportCancelled()
        _check_stop(stop)
        if proc.returncode:
            raise RuntimeError(f"{message}: {err.decode('utf-8', 'replace').strip()[-600:]}")


def _matches_fullhd(info: dict, frames: int, fps: int) -> bool:
    return (info.get("width") == W and info.get("height") == H
            and info.get("rotation") == 0 and info.get("sar") == 1
            and info.get("fps") == info.get("nominal_fps") == fps
            and info.get("frames") == frames and abs(info["duration"] * fps - frames) < .001
            and info.get("codec") == "h264" and info.get("pix_fmt") == "yuv420p")


def fullhd_clip(src: str, render_dir: str, frames: int, fps: int, stop=None, source_seconds=None) -> str:
    """Отдельный исходник под размер, частоту и длину клипа. В Premiere он идёт при 100% без Time Remap."""
    _check_stop(stop)
    info = probe(src)
    if frames < 1 or fps < 1 or info["duration"] <= 0 or "width" not in info:
        raise ValueError(tr("Не удалось определить длительность видео ", "Could not determine the video duration for ",
                            "Не вдалося визначити тривалість відео ") + str(src))
    if source_seconds is None and _matches_fullhd(info, frames, fps) and os.path.splitext(src)[1].lower() in (".mp4", ".mov", ".m4v"):
        return src
    st = os.stat(src)
    spec = (os.path.normcase(os.path.abspath(src)), st.st_size, st.st_mtime_ns, frames, fps, W, H, 2, source_seconds)
    uid = hashlib.sha256(repr(spec).encode()).hexdigest()[:16]
    d = os.path.join(render_dir, "video")
    os.makedirs(d, exist_ok=True)
    stem = os.path.splitext(os.path.basename(src))[0][:45]
    out = os.path.join(d, f"{stem}_{uid}.mp4")
    if os.path.isfile(out):
        try:
            if _matches_fullhd(probe(out), frames, fps):
                return out
        except RuntimeError:
            pass  # неполная или повреждённая копия — пересоберём

    # FFmpeg сам применяет поворот камеры. DAR включает пропорции пикселя (например, 1440×1080 с SAR 4:3).
    # Сначала обрезаем по центру, чтобы не увеличивать зря весь вертикальный кадр.
    # Начало обрезки выравниваем по сетке цветности. Нечётный сдвиг 10-битного YUV 4:2:0
    # с exact=1 на некоторых версиях FFmpeg меняет цвет всего изображения.
    size = (f"crop=w='max(1,round(iw*min(1,{W}/{H}/dar)))':h='max(1,round(ih*min(1,dar*{H}/{W})))':"
            "x='trunc((iw-ow)/(2*hsub))*hsub':y='trunc((ih-oh)/(2*vsub))*vsub':exact=1,"
            f"scale={W}:{H}:flags=lanczos,setsar=1,format=yuv420p")
    factor = frames / (fps * (source_seconds or info["duration"]))
    timing = f"settb=AVTB,setpts=(PTS-STARTPTS)*{factor:.15g},fps={fps}:start_time=0:round=near"
    # Замедление дублирует уже уменьшенные кадры, ускорение отбрасывает лишние до масштабирования.
    vf = f"{size},{timing}" if factor >= 1 else f"{timing},{size}"
    # Последнее изображение при замедлении тоже нужно удерживать полный интервал исходного кадра.
    count = info["frames"] or round(info["duration"] * (info["fps"] or info["nominal_fps"]))
    pad = math.ceil(frames / max(1, count)) + 2
    vf += f",tpad=stop_mode=clone:stop={pad}"
    fd, tmp = tempfile.mkstemp(suffix=".part.mp4", dir=d)
    os.close(fd)
    try:
        cmd = ["ffmpeg", "-v", "error", "-nostdin", "-xerror", "-y", "-i", src, "-map", "0:V:0", "-an", "-sn",
               "-map_metadata", "-1", "-map_chapters", "-1", "-vf", vf, "-frames:v", str(frames),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp]
        _encode(cmd, stop, tr("Не удалось подготовить Full HD для ", "Could not prepare Full HD for ",
                              "Не вдалося підготувати Full HD для ") + str(src))
        if not _matches_fullhd(probe(tmp), frames, fps):
            raise RuntimeError(tr("Неверный размер или длина копии {0}. Ожидалось {1}×{2}, {3} кадров при {4} к/с.",
                                  "Incorrect size or duration for {0}. Expected {1}×{2}, {3} frames at {4} fps.",
                                  "Неправильний розмір або тривалість копії {0}. Очікувалося {1}×{2}, {3} кадрів за {4} к/с.")
                               .format(src, W, H, frames, fps))
        os.replace(tmp, out)
        return out
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


class Lanes:
    """Клипы на одной дорожке не могут налезать — раскидываем по нескольким."""
    def __init__(self):
        self.tracks: list[list] = []

    def put(self, item: dict):
        for tr in self.tracks:
            if tr[-1]["e"] <= item["s"]:
                tr.append(item)
                return
        self.tracks.append([item])


# ------------------------------------------------------------------ модель монтажа
# язык = {name, blocks: [{voice, shots: [{path, fx}]}]}; блок = кусок, который подгоняется под одну озвучку.
# shot.fx — пресет перехода НА этот кадр ("" = без перехода). Музыка и длины не хранятся — считаются в layout().
def assign_fx(n: int, names: list[str], mode: str = "random") -> list[str]:
    """Переходы на n кадров подряд: order — по кругу в заданном порядке, random — случайно, но один и тот же не два раза подряд."""
    if not names:
        return [""] * n
    if mode == "order":
        return [names[i % len(names)] for i in range(n)]
    out = []
    for _ in range(n):
        pool = [x for x in names if not out or x != out[-1]] or names
        out.append(random.choice(pool))
    return out


class MediaError(RuntimeError):
    def __init__(self, path, reason):
        self.path = path
        super().__init__(f"Не удалось прочитать файл {path}. {reason}")


def validate_media(path, root=None):
    try:
        media = kind(path)
        if media is None:
            raise ValueError("Неизвестный формат. Пересохрани фото в JPG или PNG, видео в MP4.")
        if media != "image":
            info = probe(path)
            if info["duration"] <= 0 or ("width" if media == "video" else "channels") not in info:
                raise ValueError("Нет читаемой дорожки или длительности. Проверь файл в плеере.")
        if root and media != "audio" and not os.path.isfile(thumb(path, root)):
            raise ValueError("Не удалось декодировать кадр. Проверь кодек и целостность файла.")
    except Exception as exc:
        raise MediaError(path, exc) from exc


def tagged_music(paths, settings, index):
    tags = settings.get("music_tags", {})
    return [p for i, p in enumerate(paths) if tags.get(p, i // 3) == index]


def check_music(paths, settings, count):
    for index in range(count):
        tracks = tagged_music(paths, settings, index)
        if len(set(tracks)) < 3:
            raise ValueError(f"Язык {index+1} — нужно 3 разных трека. Назначь теги на вкладке «Музыка» (всего минимум {3*count}).")
        for path in tracks:
            validate_media(path)


def analyze(root: str, fx_names: list[str], log=print, voices: dict | list[str] | None = None, fx_mode: str = "random") -> dict:
    langs = scan(root, voices)
    if not langs:
        raise RuntimeError(tr("Языки не найдены. Проверь структуру папок — язык / глава / 1.mp4, 2.jpg…",
                              "No languages found. Check the folder structure — language / chapter / 1.mp4, 2.jpg…",
                              "Мови не знайдено. Перевір структуру папок — мова / розділ / 1.mp4, 2.jpg…"))
    model = {"root": root, "langs": []}
    for lang in langs:
        log(tr("▶ Язык {0} · читаю файлы", "▶ Language {0} · reading files", "▶ Мова {0} · читаю файли").format(lang["name"]))
        if lang["voice"]:
            blocks = [{"voice": lang["voice"], "shots": [p for ch in lang["chapters"] for p in ch["items"]]}]
        else:
            blocks = [{"voice": ch["voice"], "shots": ch["items"]} for ch in lang["chapters"]]
        for b in blocks:
            for p in [b["voice"], *b["shots"]]:
                if p:
                    validate_media(p, root)
        # переходы по всему языку сразу (склейки идут и через границы глав); у самого первого кадра склейки нет
        seq = iter([""] + assign_fx(sum(len(b["shots"]) for b in blocks) - 1, fx_names, fx_mode))
        for b in blocks:
            b["shots"] = [{"path": p, "fx": next(seq)} for p in b["shots"]]
        if lang.get("voice_mismatch"):
            log(tr("  [!] {0} · Число глав ({1}) и файлов озвучки не совпадает. Разложил их по порядку.",
                   "  [!] {0} · The number of voice-over files differs from the chapter count ({1}). Files were assigned in order.",
                   "  [!] {0} · Кількість розділів ({1}) і файлів озвучення не збігається. Файли розподілено по черзі.")
                .format(lang["name"], len(lang["chapters"])))
        if not all(b["voice"] for b in blocks):
            log(tr("  [!] {0} · В главах без озвучки сохранена исходная длина клипов.",
                   "  [!] {0} · Chapters without voice-over keep the original clip durations.",
                   "  [!] {0} · У розділах без озвучення збережено початкову тривалість кліпів.").format(lang["name"]))
        model["langs"].append({"name": lang["name"], "blocks": blocks})
    return model


def layout(lang: dict, li: int, music: list[str], fx: dict, s: dict) -> dict:
    """Раскладка языка по дорожкам в кадрах: {fps, total, cuts, tracks: {V1, V2, A1, A2: […], V3, A3: [[…]]}}."""
    s = {**DEFAULTS, **s}
    fps = max(1, int(s["fps"]))
    F = lambda t: int(round(t * fps))
    v1, v2, a1, cuts = [], [], [], []
    pos = 0.0  # секунды; кадры считаем от накопленной суммы, чтобы не копилась ошибка округления
    # Выравнивание скорости видео между главами (когда глав с озвучкой несколько).
    voiced_blocks = []
    for b in lang["blocks"]:
        v_dur = probe(b["voice"])["duration"] if b["voice"] else None
        if v_dur:
            paths = [sh["path"] for sh in b["shots"]]
            is_v = [kind(p) == "video" for p in paths]
            nat = [probe(p)["duration"] if iv else s["photo_sec"] for p, iv in zip(paths, is_v)]
            voiced_blocks.append((v_dur, is_v, nat))
    global_speed = None
    global_photo = float(s["photo_sec"])
    if len(voiced_blocks) > 1:
        tot_voice = sum(vd for vd, _, _ in voiced_blocks)
        tot_vn = sum(n for _, ivs, ns in voiced_blocks for n, iv in zip(ns, ivs) if iv)
        tot_nv = sum(ivs.count(True) for _, ivs, _ in voiced_blocks)
        tot_nph = sum(ivs.count(False) for _, ivs, _ in voiced_blocks)
        pct = float(s["photo_pct"]) or 0.0
        if pct and tot_nv and tot_nph:
            k = pct / 100.0
            global_photo = k * tot_voice / (tot_nv + k * tot_nph)
        if tot_vn > 0:
            tot_rest = max(1.0, tot_voice - global_photo * tot_nph)
            global_speed = max(50.0, min(140.0, 100.0 * tot_vn / tot_rest))

    for bi, b in enumerate(lang["blocks"]):
        voice = probe(b["voice"]) if b["voice"] else None
        if voice:
            a1.append({"s": F(pos), "e": F(pos + voice["duration"]), "path": b["voice"], "kind": "voice", "db": s["audio_levels"].get(b["voice"], 0)})
        paths = [sh["path"] for sh in b["shots"]]
        is_v = [kind(p) == "video" for p in paths]
        nat = [probe(p)["duration"] if iv else s["photo_sec"] for p, iv in zip(paths, is_v)]
        fixed = [sh.get("len") for sh in b["shots"]]
        ph_sec, pct_arg = s["photo_sec"], (float(s["photo_pct"]) or None)
        if global_speed is not None and voice and not any(fixed):
            v_sum = sum(n for n, iv in zip(nat, is_v) if iv)
            nph = is_v.count(False)
            if v_sum > 0 and nph > 0:
                ideal_v = 100.0 * v_sum / global_speed
                ideal_ph = (voice["duration"] - ideal_v) / nph
                lo_ph, hi_ph = max(1.5, global_photo * 0.5), max(global_photo * 1.8, 12.0)
                ph_sec = max(lo_ph, min(hi_ph, ideal_ph))
                pct_arg = None
                nat = [n if iv else ph_sec for n, iv in zip(nat, is_v)]
        lens = fit(nat, is_v, voice["duration"] if voice else None, ph_sec, fixed, pct_arg)
        max_spd = max(110.0, global_speed * 1.15) if global_speed is not None else None
        for si, (sh, iv, n, ln) in enumerate(zip(b["shots"], is_v, nat, lens)):
            a, e = F(pos), F(pos + ln)
            pos += ln
            if e <= a:
                continue
            spd = round(100 * n / ((e - a) / fps), 2) if iv else None
            if spd is not None and max_spd is not None and spd > max_spd and not sh.get("len"):
                spd = round(max_spd, 2)
            it = {"s": a, "e": e, "path": sh["path"], "kind": "video" if iv else "photo", "bi": bi, "si": si,
                  "speed": spd}
            v1.append(it)
            if not iv:
                v2.append({**it, "kind": "top"})
            if a:
                cuts.append({"t": a, "bi": bi, "si": si, "fx": sh["fx"]})
    total = F(pos)

    # Для старых проектов с неполным набором оставляем прежнюю очередь до первой разметки.
    if s.get("music_tags") or len(music) >= 9:
        music = tagged_music(music, s, li)
    elif music:
        music = music[li % len(music):] + music[:li % len(music)]
    a2, t, i = [], 0, 0
    while music and (not i or total - t > F(20)) and t < total:
        p = music[i % len(music)]
        ln = F(probe(p)["duration"])
        if ln <= 0:
            raise MediaError(p, "Нулевая длительность аудио.")
        overlap = 0
        if a2:
            prev = a2[-1]
            overlap = max(0, min(F(s["crossfade_sec"]), ln // 2, (prev["e"] - prev["s"]) // 2, total - t))
            prev["out"] = overlap
        start = t - overlap
        t = min(total, start + ln)
        a2.append({"s": start, "e": t, "path": p, "kind": "music", "lane": i % 2 if s["crossfade_sec"] else 0,
                   "in": overlap, "out": 0, "db": s["audio_levels"].get(p, 0)})
        i += 1

    # переходы: звук и оверлей начинаются вместе так, чтобы кадр склейки пресета пришёлся на саму склейку
    a3, v3 = Lanes(), Lanes()
    for link, c in enumerate(cuts, 1):
        pr = fx.get(c["fx"]) or {}
        a = max(0, c["t"] - F(pr.get("cut") or 0))
        for p, lanes, k in ((pr.get("sound"), a3, "sfx"), (pr.get("overlay"), v3, "ovl")):
            if p:
                src = probe(p)
                duration = (src.get("audio_duration") if k == "sfx" else None) or src["duration"]
                lanes.put({"s": a, "e": min(total, a + max(1, F(duration))), "path": p, "kind": k, "fx": c["fx"],
                           "link": link, "db": pr.get("db") or 0.0})
    return {"name": lang["name"], "fps": fps, "total": total, "cuts": cuts,
            "tracks": {"V1": v1, "V2": v2, "V3": v3.tracks, "A1": a1, "A2": a2, "A3": a3.tracks}}


def bake_sfx(src: str, db: float, render_dir: str) -> str:
    """Копия звука с громкостью db (wav 48 кГц); при усилении — лимитер, чтобы не хрипело. Кешируется."""
    out_dir = os.path.join(render_dir, "sfx")
    os.makedirs(out_dir, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", os.path.splitext(os.path.basename(src))[0])
    out = os.path.join(out_dir, f"{stem}_{hashlib.md5(os.path.abspath(src).encode()).hexdigest()[:6]}_{db:+.1f}dB.wav")
    if not (os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(src)):
        af = f"volume={db:.2f}dB" + (",alimiter=limit=0.98:level=false" if db > 0 else "")
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vn", "-af", af, "-ar", "48000", "-c:a", "pcm_s16le", out],
                           capture_output=True, creationflags=NOWIN)
        if r.returncode:
            msg = tr("Ошибка обработки звука перехода", "Could not process transition audio", "Не вдалося обробити звук переходу")
            raise RuntimeError(f"{msg} {src}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return out


def track_names(lay: dict) -> dict:
    """Имена дорожек — одни и те же в Яйцеслопе и в Premiere."""
    T = lay["tracks"]
    return {"V1": "VIDEO 1", "V2": "VIDEO 2", "V3": [f"FX {k + 1}" for k in range(len(T["V3"]))], "FADE": "FADE",
            "A1": "VO 1", "A2": "MUSIC 1", "A3": [f"SFX {k + 1}" for k in range(len(T["A3"]))]}


def tname(name: str) -> str:
    return f' MZ.TrackName="{escape(name)}"' if name else ""


def opacity(a: float, b: float, at: int, length: int) -> str:
    """Opacity с двумя ключами: a на кадре at клипа → b на последнем кадре."""
    at = max(0, min(at, length - 2))
    values = (f"<keyframe><when>{at}</when><value>{a}</value></keyframe>"
              f"<keyframe><when>{length - 1}</when><value>{b}</value></keyframe>") if length > 1 else f"<value>{b}</value>"
    return ("<filter><effect><name>Opacity</name><effectid>opacity</effectid><effectcategory>motion</effectcategory>"
            f"<effecttype>motion</effecttype><mediatype>video</mediatype><parameter{PP}><parameterid>opacity</parameterid>"
            f"<name>opacity</name><valuemin>0</valuemin><valuemax>100</valuemax>{values}"
            "</parameter></effect></filter>")


def black_png(render_dir: str) -> str:
    p = os.path.join(render_dir, "black_solid.png")
    if not os.path.isfile(p):
        os.makedirs(render_dir, exist_ok=True)
        Image.new("RGB", (W, H), (0, 0, 0)).save(p)
    return p


def bake_fade(src: str, length: float, fade: float, render_dir: str, remaining: float | None = None, intro=0, outro=0) -> str:
    """Общая огибающая до конца ролика, даже если на затухание попала склейка двух треков."""
    out_dir = os.path.join(render_dir, "music")
    os.makedirs(out_dir, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", os.path.splitext(os.path.basename(src))[0])
    remaining = length if remaining is None else remaining
    samples, end, fade_samples, inc, dec = (max(0, round(t * 48000)) for t in (length, remaining, fade, intro, outro))
    spec = ("exp-v1", os.path.abspath(src), os.stat(src).st_mtime_ns, samples, end, fade_samples, inc, dec)
    uid = hashlib.sha256(repr(spec).encode()).hexdigest()[:12]
    out = os.path.join(out_dir, f"{stem}_{uid}_{length:.2f}s_fade{fade:.2f}.wav")
    if not (os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(src)):
        filters = ["aresample=48000", f"apad=whole_len={samples}", f"atrim=end_sample={samples}"]
        if inc:
            filters.append(f"afade=t=in:ns={max(1, inc-1)}:curve=qsin")
        if dec:
            filters.append(f"afade=t=out:ss={samples-dec}:ns={max(1, dec-1)}:curve=qsin")
        if fade_samples and end - samples < fade_samples:
            f = min(fade_samples, end)
            filters.extend([f"volume={math.exp(-11.512925 * (1-f/fade_samples)):.12f}:precision=double",
                            f"afade=t=out:ss={end-f}:ns={max(1, fade_samples-1)}:curve=exp"])
        af = ",".join(filters)
        tmp = out + ".part.wav"
        try:
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vn", "-af", af,
                                "-ar", "48000", "-c:a", "pcm_s16le", tmp], capture_output=True, creationflags=NOWIN)
            if r.returncode:
                msg = tr("Не удалось сделать затухание музыки", "Could not fade out the music", "Не вдалося створити згасання музики")
                raise RuntimeError(f"{msg} {src}: {r.stderr.decode('utf-8', 'replace').strip()}")
            os.replace(tmp, out)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    return out


def to_xml(lay: dict, s: dict, render_dir: str, stop=None, progress=None) -> str:
    s = {**DEFAULTS, **s}
    x = Xml(lay["fps"], lay["total"])
    T = lay["tracks"]
    rendered = {}
    video_count = sum(i["kind"] == "video" for i in T["V1"]) + sum(map(len, T["V3"]))
    video_index = 0

    def photo(p):
        if p not in rendered:
            rendered[p] = render_photo(p, render_dir, s)
        return rendered[p]

    def vclip(it):
        nonlocal video_index
        _check_stop(stop)
        if it["kind"] in ("photo", "top"):
            still = {"width": W, "height": H}
            if it["kind"] == "photo":
                return x.clip(photo(it["path"])[0], still, it["s"], it["e"], fx=motion((s["bg_start"], s["bg_end"]), it["e"] - it["s"]), still=True)
            top = photo(it["path"])[1]
            with Image.open(top) as im:
                still = {"width": im.width, "height": im.height}
            return x.clip(top, still, it["s"], it["e"], still=True,
                          fx=motion((float(s["photo_start"]), float(s["photo_end"])), it["e"] - it["s"]))
        src, n = it["path"], it["e"] - it["s"]
        info = probe(src)
        overlay = it["kind"] == "ovl"
        blend = "screen" if overlay else "normal"
        if s["premiere_fullhd"]:
            video_index += 1
            if progress:
                progress(video_index, video_count)
            # Переход на последней склейке можно обрезать, но нельзя менять его скорость.
            length = max(1, round(info["duration"] * x.fps)) if overlay else n
            used = n * (it.get("speed") or 100) / (100 * x.fps)
            trim = used if not overlay and used < info["duration"] - .5 / x.fps else None
            path = fullhd_clip(src, render_dir, length, x.fps, stop, trim)
            return x.clip(path, probe(path), it["s"], it["e"], blend=blend, name=os.path.basename(src))
        sp = it.get("speed") or 100
        retimed = abs(sp - 100) > 0.05
        used_frames = min(info["duration"] * x.fps, n * sp / 100.0)
        trimmed = used_frames < info["duration"] * x.fps - 0.5
        return x.clip(src, info, it["s"], it["e"], src_frames=used_frames if (retimed or trimmed) else n,
                      fx=motion(cover(info)) + (speed(sp) if retimed else ""), blend=blend)

    FADE = max(0, min(lay["total"], round(float(s["fade_sec"]) * lay["fps"])))
    solid = [{"s": lay["total"] - FADE, "e": lay["total"], "kind": "solid"}] if FADE else []
    music_end = T["A2"][-1]["e"] if T["A2"] else 0

    def vsolid(it):
        n = it["e"] - it["s"]
        return x.clip(black_png(render_dir), {"width": W, "height": H}, it["s"], it["e"], still=True, fx=opacity(0, 100, 0, n))

    def music(i):
        _check_stop(stop)
        if i["e"] > music_end - FADE or i.get("in") or i.get("out"):
            return {**i, "path": bake_fade(i["path"], (i["e"] - i["s"]) / x.fps, min(music_end, FADE) / x.fps,
                                           render_dir, (music_end - i["s"]) / x.fps,
                                           i.get("in", 0) / x.fps, i.get("out", 0) / x.fps)}
        return i

    def baked(i):
        """Звук перехода с громкостью, вшитой в отдельный wav: Premiere получает уже нужный уровень
        (Audio Levels не даёт больше +12 dB, а у звука, взятого из видео-оверлея, ещё и не применялся)."""
        d = float(s["sfx_db"]) + float(i.get("db") or 0)
        if abs(d) < 0.01 and kind(i["path"]) == "audio":
            return {**i, "db": 0}
        return {**i, "path": bake_sfx(i["path"], d, render_dir), "db": 0}

    groups = {}
    counts = {"video": 0, "audio": 0}

    def linked(item, media, index, clip):
        if item.get("link"):
            groups.setdefault(item["link"], []).append((x.n, media, counts[media], index))
        return clip

    def vtrack(items, name=""):
        counts["video"] += bool(items)
        clips = "".join(linked(i, "video", j, vsolid(i) if i["kind"] == "solid" else vclip(i)) for j, i in enumerate(items, 1))
        return f"<track{tname(name)}><enabled>TRUE</enabled><locked>FALSE</locked>{clips}</track>" if items else ""

    def atrack(items, db, name=""):
        """Стерео-источник — две «разнесённые» дорожки L/R, как экспортирует сам Premiere; моно — одна."""
        if not items:
            return ""
        st = any(probe(i["path"]).get("channels", 2) > 1 for i in items)
        fx = lambda i: (lambda d: level(gain(d)) if abs(d) > 0.01 else "")(float(db) + float(i.get("db") or 0))  # общая + своя у пресета
        out = ""
        for k in range(2 if st else 1):
            attr = (f' currentExplodedTrackIndex="{k}" totalExplodedTrackCount="{2 if st else 1}"'
                    f' premiereTrackType="{"Stereo" if st else "Mono"}"')
            counts["audio"] += 1
            clips = "".join(linked(i, "audio", j, x.clip(i["path"], probe(i["path"]), i["s"], i["e"], fx=fx(i),
                                   audio=(min(k + 1, probe(i["path"]).get("channels", 1)), st))) for j, i in enumerate(items, 1))
            out += (f"<track{attr}{tname(name)}>{f'<outputchannelindex>{k + 1}</outputchannelindex>' if st else ''}"
                    f"{clips}<enabled>TRUE</enabled><locked>FALSE</locked></track>")
        return out

    N = track_names(lay)
    videos = (vtrack(T["V1"], N["V1"]) + vtrack(T["V2"], N["V2"]) + "".join(vtrack(tr, n) for tr, n in zip(T["V3"], N["V3"]))
              + vtrack(solid, N["FADE"]))
    audios = (atrack(T["A1"], s["voice_db"], N["A1"])
              + "".join(atrack([music(i) for i in T["A2"] if i.get("lane", 0) == lane], s["music_db"], f"MUSIC {lane+1}") for lane in (0, 1))
              + "".join(atrack([baked(i) for i in tr], 0, n) for tr, n in zip(T["A3"], N["A3"])))
    links = {}
    for group in groups.values():
        if len({g[1] for g in group}) < 2:
            continue
        refs = "".join(f"<link><linkclipref>clipitem-{cid}</linkclipref><mediatype>{media}</mediatype>"
                       f"<trackindex>{track}</trackindex><clipindex>{index}</clipindex></link>"
                       for cid, media, track, index in group)
        links.update({str(g[0]): refs for g in group})

    def add_links(match):
        return match[1] + links.get(match[2], "") + "</clipitem>"

    pattern = r'(<clipitem id="clipitem-(\d+)".*?)</clipitem>'
    videos, audios = (re.sub(pattern, add_links, xml, flags=re.S) for xml in (videos, audios))
    vfmt = (f"<format><samplecharacteristics><width>{W}</width><height>{H}</height>"
            f"<pixelaspectratio>square</pixelaspectratio>{x.rate}</samplecharacteristics></format>")
    afmt = "<format><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics></format>"
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="5">'
            f'<sequence explodedTracks="true"><name>{escape(lay["name"])}</name><duration>{lay["total"]}</duration>{x.rate}'
            f"<media><video>{vfmt}{videos}</video><audio><numOutputChannels>2</numOutputChannels>{afmt}{audios}</audio></media>"
            "</sequence></xmeml>\n")


def export(model: dict, music: list[str], fx: dict, s: dict, log=print, stop=None, progress=None) -> list[str]:
    root = model["root"]
    out_dir = os.path.join(root, "_premiere")
    os.makedirs(out_dir, exist_ok=True)
    documents, seqs = {}, []
    for li, lang in enumerate(model["langs"]):
        _check_stop(stop)
        log(tr("▶ Язык {0} · подготовка медиа и XML", "▶ Language {0} · preparing media and XML",
               "▶ Мова {0} · підготовка медіафайлів і XML").format(lang["name"]))
        lay = layout(lang, li, music, fx, s)
        if any(not b["voice"] for b in lang["blocks"]):
            lay["name"] += " NO VOICE"
        xml = to_xml(lay, s, os.path.join(root, "_render"), stop, progress)
        path = os.path.join(out_dir, f"{lay['name']}.xml")
        documents[path] = xml
        log(tr("  {0} · клипов — {1}, длина — {2:.1f} с", "  {0} · clips — {1}, duration — {2:.1f} s",
               "  {0} · кліпів — {1}, тривалість — {2:.1f} с")
            .format(lang["name"], len(lay["tracks"]["V1"]), lay["total"] / lay["fps"]))
        # в общем файле id клипов/файлов у каждой секвенции свои, иначе Premiere склеит чужие ссылки
        seq = re.search(r"<sequence.*</sequence>", xml, re.S).group(0)
        seqs.append(re.sub(r'id="(file|clipitem)-', rf'id="{li + 1}-\1-', seq.replace("<linkclipref>clipitem-", f"<linkclipref>{li+1}-clipitem-")))
    if len(seqs) > 1:  # плюс один XML со всеми языками — секвенциями одного проекта
        path = os.path.join(out_dir, "все языки.xml")
        documents[path] = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="5"><project>'
                           f"<name>{escape(os.path.basename(os.path.normpath(root)))}</name><children>{''.join(seqs)}</children></project></xmeml>\n")
        log(tr("  Все языки в одном XML · секвенций — {0}", "  All languages in one XML · sequences — {0}",
               "  Усі мови в одному XML · секвенцій — {0}").format(len(seqs)))
    # При отмене не затираем прошлый экспорт. Готовые клипы пригодятся при следующей попытке.
    _check_stop(stop)
    for path, xml in documents.items():
        fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(xml)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    return list(documents)


def diag(model: dict, li: int, music: list[str], fx: dict, s: dict) -> str:
    """Тестовые XML по одной фиче — если Premiere не открывает полный монтаж, видно, на чём он спотыкается."""
    lay = layout(model["langs"][li], li, music, fx, s)
    T = lay["tracks"]
    plain = []  # стоки без смены скорости: длина = исходник (не длиннее клипа)
    for i in T["V1"]:
        if i["kind"] == "video":
            plain.append({**i, "speed": 100, "e": min(i["e"], i["s"] + int(probe(i["path"])["duration"] * lay["fps"]))})
    empty = {"V1": [], "V2": [], "V3": [], "A1": [], "A2": [], "A3": []}
    parts = {
        "1 стоки без скорости": {"V1": plain},
        "2 стоки со скоростью": {"V1": [i for i in T["V1"] if i["kind"] == "video"]},
        "3 фото с блюром и наездом": {"V1": [i for i in T["V1"] if i["kind"] == "photo"], "V2": T["V2"]},
        "4 озвучка и музыка": {"A1": T["A1"], "A2": T["A2"]},
        "5 переходы": {"V3": T["V3"], "A3": T["A3"]},
        "6 всё": T,
    }
    out = os.path.join(model["root"], "_premiere", "проверка")
    os.makedirs(out, exist_ok=True)
    for name, tr in parts.items():
        with open(os.path.join(out, f"{name}.xml"), "w", encoding="utf-8") as f:
            f.write(to_xml({**lay, "name": name, "tracks": {**empty, **tr}}, s, os.path.join(model["root"], "_render")))
    return out


def proxy_path(path: str, root: str, h: int) -> str:
    name = f"{os.path.splitext(os.path.basename(path))[0]}_{hashlib.md5(os.path.abspath(path).encode()).hexdigest()[:8]}.mp4"
    return os.path.join(root, "_render", "proxy", str(h), name)


def proxy(path: str, root: str, h: int, stop=None) -> str:
    """Лёгкая копия видео для превью (как пониженное качество в AE): h px по высоте, ключ каждые 10 кадров —
    чтобы перемотка на склейку не тормозила. Без звука: декодеры превью и так muted. Кеш в _render/proxy/<h>."""
    _check_stop(stop)
    out = proxy_path(path, root, h)
    if os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(path):
        return out
    os.makedirs(os.path.dirname(out), exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".part.mp4", dir=os.path.dirname(out))
    os.close(fd)
    try:
        cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", path, "-map", "0:V:0", "-vf", f"scale=-2:{h}",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-g", "10", "-pix_fmt", "yuv420p", "-an", tmp]
        _encode(cmd, stop, tr("Не удалось создать прокси для ", "Could not create a proxy for ",
                              "Не вдалося створити проксі для ") + str(path))
        os.replace(tmp, out)
        return out
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def thumb(path: str, root: str) -> str:
    """Превью кадра для таймлайна (jpg высотой 90 px), кешируется в _render/thumbs."""
    d = os.path.join(root, "_render", "thumbs")
    out = os.path.join(d, re.sub(r"[^\w.-]+", "_", os.path.relpath(path, root)) + ".jpg")
    if not os.path.isfile(out) or os.path.getmtime(out) < os.path.getmtime(path):
        os.makedirs(d, exist_ok=True)
        if kind(path) == "image":
            im = read_photo(path)
            im.thumbnail((320, 90))
            _on_black(im).save(out, quality=80)
        else:
            t = min(1.0, probe(path)["duration"] / 2)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                            "-vf", "scale=-2:90", out], capture_output=True, creationflags=NOWIN)
    return out
