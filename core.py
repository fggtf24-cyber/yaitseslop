"""Сборка таймлайна из папок «мова/глава/1.mp4, 2.jpg…» и экспорт в Premiere (FCP7 XML / xmeml v4)."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import random
import re
import subprocess
from urllib.parse import quote
from xml.sax.saxutils import escape

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

VIDEO = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
IMAGE = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
W, H = 1920, 1080
NOWIN = 0x08000000 if os.name == "nt" else 0  # ffprobe без мигающих консолей

DEFAULTS = {
    "fps": 25,
    "photo_sec": 5.0,      # «натуральная» длина фото до подгонки под озвучку
    "zoom": 8.0,           # медленный наезд на фото, % за клип
    "photo_size": 88,      # фото поверх фона, % от кадра
    "blur": 40,            # радиус блюра фона
    "darken": 45,          # затемнение фона, %
    "shadow": 60,          # непрозрачность тени, %
    "music_level": 20,     # громкость музыки, % (линейно)
    "music_per_lang": True,  # своя очередь музыки для каждой мовы (сдвиг по кругу)
    "preview_q": 1,        # качество превью: 1 — исходники, 2/3/4 — прокси ½, ⅓, ¼ (как в After Effects)
    "keys": {},            # свои горячие клавиши {действие: ["Ctrl+Z", …]}; пусто — как в Premiere
}


def nkey(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def kind(path: str) -> str | None:
    e = os.path.splitext(path)[1].lower()
    return "video" if e in VIDEO else "image" if e in IMAGE else "audio" if e in AUDIO else None


@functools.lru_cache(maxsize=None)
def probe(path: str) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,width,height,channels,sample_rate:stream_tags=rotate:stream_side_data=rotation",
         "-of", "json", path], capture_output=True, creationflags=NOWIN)
    if out.returncode:
        raise RuntimeError(f"ffprobe не открыл {path}: {out.stderr.decode('utf-8', 'replace').strip()}")
    j = json.loads(out.stdout)
    info = {"path": path, "duration": float(j.get("format", {}).get("duration") or 0)}
    for s in j.get("streams", []):
        if s.get("codec_type") == "video" and "width" not in info:
            w, h = s.get("width") or W, s.get("height") or H
            rot = abs(int(float((s.get("tags") or {}).get("rotate")
                                or next((d.get("rotation") for d in s.get("side_data_list") or [] if "rotation" in d), 0))))
            info["width"], info["height"] = (h, w) if rot % 180 == 90 else (w, h)
        if s.get("codec_type") == "audio" and "channels" not in info:
            info["channels"], info["sample_rate"] = s.get("channels") or 2, int(s.get("sample_rate") or 48000)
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
                if k in ("video", "image") and stem.isdigit():
                    ch["items"].append(f.path)
                elif k == "audio" and not stem.isdigit() and not ch["voice"]:
                    ch["voice"] = f.path
            if ch["items"]:
                lang["chapters"].append(ch)
    return lang


def apply_voice_dir(lang: dict, folder: str) -> None:
    """Озвучка из отдельной папки: 001.mp3, 002.mp3… — по главам по порядку; без номерных — один файл на всю мову; result.* не берём."""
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


def scan(root: str, voices: dict | None = None) -> list[dict]:
    """[{name, path, voice, chapters: [{name, voice, items: [path]}]}]; мова/глава — папки, кадры — файлы с номером.
    voices: {папка мовы: папка с озвучкой}. Если root — сама папка мовы, она и будет единственной мовой."""
    langs = [scan_lang(d.path) for d in sorted(os.scandir(root), key=lambda d: nkey(d.name))
             if d.is_dir() and not d.name.startswith("_")]
    langs = [l for l in langs if l["chapters"]] or [l for l in [scan_lang(root)] if l["chapters"]]
    for l in langs:
        folder = (voices or {}).get(l["path"])
        if folder and os.path.isdir(folder):
            apply_voice_dir(l, folder)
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
                out.append({"name": d.name, "sound": snd, "overlay": ovl})
    return out


# ------------------------------------------------------------------ подгонка под озвучку
def fit(nat: list[float], is_video: list[bool], target: float | None, photo_sec: float,
        fixed: list[float | None] | None = None) -> list[float]:
    """Длины клипов на таймлайне. Фото держат photo_sec, видео ускоряются/замедляются, чтобы закрыть озвучку.
    fixed — длины, которые задали руками (сдвинули склейку): их держим, остальное подгоняем под остаток."""
    if fixed and any(fixed):
        if not target:
            return [f or n for f, n in zip(fixed, nat)]
        free = [i for i, f in enumerate(fixed) if not f]
        rest = target - sum(f for f in fixed if f)
        if not free or rest <= 0.04 * len(free):  # руками заняли всю озвучку — ужимаем всё поровну
            k = target / sum(f or n for f, n in zip(fixed, nat))
            return [(f or n) * k for f, n in zip(fixed, nat)]
        sub = iter(fit([nat[i] for i in free], [is_video[i] for i in free], rest, photo_sec))
        return [f or next(sub) for f in fixed]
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
def render_photo(src: str, out_dir: str, s: dict) -> tuple[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, re.sub(r"[^\w.-]+", "_", os.path.relpath(src, os.path.dirname(os.path.dirname(os.path.dirname(src))))))
    bg_p, top_p = base + "_bg.jpg", base + "_top.png"
    tag = f"{os.path.getmtime(src)}|{s['photo_size']}|{s['blur']}|{s['darken']}|{s['shadow']}"
    if os.path.isfile(top_p) and os.path.isfile(base + ".tag") and open(base + ".tag").read() == tag:
        return bg_p, top_p
    img = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    bg = ImageOps.fit(img, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(s["blur"]))
    ImageEnhance.Brightness(bg).enhance(1 - s["darken"] / 100).save(bg_p, quality=92)
    k = s["photo_size"] / 100
    ph = ImageOps.contain(img, (int(W * k), int(H * k)), Image.LANCZOS)
    x, y = (W - ph.width) // 2, (H - ph.height) // 2
    shadow = Image.new("L", (W, H), 0)
    shadow.paste(int(255 * s["shadow"] / 100), (x + 12, y + 18, x + ph.width + 12, y + ph.height + 18))
    top = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    top.putalpha(shadow.filter(ImageFilter.GaussianBlur(22)))
    top.paste(ph, (x, y))
    top.save(top_p)
    open(base + ".tag", "w").write(tag)
    return bg_p, top_p


# ------------------------------------------------------------------ XML
def pathurl(path: str) -> str:
    p = os.path.abspath(path).replace("\\", "/")
    if len(p) > 1 and p[1] == ":":
        return "file://localhost/" + p[0] + "%3a" + quote(p[2:], safe="/")
    return "file://localhost" + quote(p, safe="/")


class Xml:
    def __init__(self, fps: int):
        self.fps, self.ids, self.n = fps, {}, 0
        self.rate = f"<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>"

    def F(self, t: float) -> int:
        return int(round(t * self.fps))

    def file(self, info: dict) -> str:
        p = info["path"]
        if p in self.ids:
            return f'<file id="{self.ids[p]}"/>'
        self.ids[p] = fid = f"file-{len(self.ids) + 1}"
        media = ""
        if "width" in info:
            media += (f"<video><samplecharacteristics>{self.rate}<width>{info['width']}</width><height>{info['height']}</height>"
                      "<pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance></samplecharacteristics></video>")
        if "channels" in info:
            media += (f"<audio><samplecharacteristics><depth>16</depth><samplerate>{info['sample_rate']}</samplerate>"
                      f"</samplecharacteristics><channelcount>{info['channels']}</channelcount></audio>")
        return (f'<file id="{fid}"><name>{escape(os.path.basename(p))}</name><pathurl>{escape(pathurl(p))}</pathurl>'
                f"{self.rate}<duration>{max(1, self.F(info['duration']))}</duration><media>{media}</media></file>")

    def clip(self, info: dict, start: int, end: int, src_in: int = 0, fx: str = "", audio: bool = False, dur: int | None = None) -> str:
        self.n += 1
        st = "<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>" if audio else ""
        return (f'<clipitem id="clipitem-{self.n}"><name>{escape(os.path.basename(info["path"]))}</name><enabled>TRUE</enabled>'
                f"<duration>{dur or max(end - start + src_in, self.F(info['duration']))}</duration>{self.rate}"
                f"<start>{start}</start><end>{end}</end><in>{src_in}</in><out>{src_in + end - start}</out>"
                f"{self.file(info)}{st}{fx}</clipitem>")


def motion(scale: float | tuple[float, float], length: int = 0) -> str:
    """Basic Motion → Scale; кортеж = два линейных ключа (начало и конец клипа)."""
    if isinstance(scale, tuple):
        val = (f"<keyframe><when>0</when><value>{scale[0]:.2f}</value></keyframe>"
               f"<keyframe><when>{max(1, length - 1)}</when><value>{scale[1]:.2f}</value></keyframe>")
    else:
        val = f"<value>{scale:.2f}</value>"
    return ("<filter><effect><name>Basic Motion</name><effectid>basic</effectid><effectcategory>motion</effectcategory>"
            "<effecttype>motion</effecttype><mediatype>video</mediatype><parameter><parameterid>scale</parameterid>"
            f"<name>Scale</name><valuemin>0</valuemin><valuemax>1000</valuemax>{val}</parameter></effect></filter>")


def speed(pct: float) -> str:
    return ("<filter><effect><name>Time Remap</name><effectid>timeremap</effectid><effectcategory>motion</effectcategory>"
            "<effecttype>motion</effecttype><mediatype>video</mediatype>"
            "<parameter><parameterid>variablespeed</parameterid><name>variablespeed</name><valuemin>0</valuemin><valuemax>1</valuemax><value>0</value></parameter>"
            f"<parameter><parameterid>speed</parameterid><name>speed</name><valuemin>-100000</valuemin><valuemax>100000</valuemax><value>{pct:.4f}</value></parameter>"
            "<parameter><parameterid>reverse</parameterid><name>reverse</name><value>FALSE</value></parameter>"
            "<parameter><parameterid>frameblending</parameterid><name>frameblending</name><value>FALSE</value></parameter>"
            "</effect></filter>")


def level(lin: float) -> str:
    return ("<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effectcategory>audiolevels</effectcategory>"
            "<effecttype>audiolevels</effecttype><mediatype>audio</mediatype><parameter><parameterid>level</parameterid>"
            f"<name>Level</name><valuemin>0</valuemin><valuemax>3.98109</valuemax><value>{lin:.4f}</value></parameter></effect></filter>")


def cover(info: dict) -> float:
    return max(W / info.get("width", W), H / info.get("height", H)) * 100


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


def track(items: list[str], stereo: bool | None = None) -> str:
    attr = "" if stereo is None else f' premiereTrackType="{"Stereo" if stereo else "Mono"}"'
    return f"<track{attr}><enabled>TRUE</enabled><locked>FALSE</locked>{''.join(items)}</track>"


# ------------------------------------------------------------------ модель монтажа
# мова = {name, blocks: [{voice, shots: [{path, fx}]}]}; блок = кусок, который подгоняется под одну озвучку.
# shot.fx — пресет перехода НА этот кадр ("" = без перехода). Музыка и длины не хранятся — считаются в layout().
def analyze(root: str, fx_names: list[str], log=print, voices: dict | None = None) -> dict:
    langs = scan(root, voices)
    if not langs:
        raise RuntimeError("Не нашёл ни одной мовы: нужна структура <папка>/<мова>/<глава>/1.mp4, 2.jpg…")
    model = {"root": root, "langs": []}
    for lang in langs:
        log(f"▶ Мова {lang['name']}: читаю файлы")
        if lang["voice"]:
            blocks = [{"voice": lang["voice"], "shots": [p for ch in lang["chapters"] for p in ch["items"]]}]
        else:
            blocks = [{"voice": ch["voice"], "shots": ch["items"]} for ch in lang["chapters"]]
        for b in blocks:
            for p in [b["voice"], *b["shots"]]:
                if p and kind(p) != "image":
                    probe(p)
            for p in b["shots"]:
                thumb(p, root)
            b["shots"] = [{"path": p, "fx": random.choice(fx_names) if fx_names else ""} for p in b["shots"]]
        if lang.get("voice_mismatch"):
            log(f"  [!] {lang['name']}: глав {len(lang['chapters'])}, а номерных файлов озвучки другое число — разложил по порядку")
        if not all(b["voice"] for b in blocks):
            log(f"  [!] {lang['name']}: не у всех глав есть озвучка — там будет натуральная длина")
        model["langs"].append({"name": lang["name"], "blocks": blocks})
    return model


def layout(lang: dict, li: int, music: list[str], fx: dict, s: dict) -> dict:
    """Раскладка мовы по дорожкам в кадрах: {fps, total, cuts, tracks: {V1, V2, A1, A2: […], V3, A3: [[…]]}}."""
    s = {**DEFAULTS, **s}
    fps = max(1, int(s["fps"]))
    F = lambda t: int(round(t * fps))
    v1, v2, a1, cuts = [], [], [], []
    pos = 0.0  # секунды; кадры считаем от накопленной суммы, чтобы не копилась ошибка округления
    for bi, b in enumerate(lang["blocks"]):
        voice = probe(b["voice"]) if b["voice"] else None
        if voice:
            a1.append({"s": F(pos), "e": F(pos + voice["duration"]), "path": b["voice"], "kind": "voice"})
        paths = [sh["path"] for sh in b["shots"]]
        is_v = [kind(p) == "video" for p in paths]
        nat = [probe(p)["duration"] if iv else s["photo_sec"] for p, iv in zip(paths, is_v)]
        lens = fit(nat, is_v, voice["duration"] if voice else None, s["photo_sec"], [sh.get("len") for sh in b["shots"]])
        for si, (sh, iv, n, ln) in enumerate(zip(b["shots"], is_v, nat, lens)):
            a, e = F(pos), F(pos + ln)
            pos += ln
            if e <= a:
                continue
            it = {"s": a, "e": e, "path": sh["path"], "kind": "video" if iv else "photo", "bi": bi, "si": si,
                  "speed": round(100 * n / ((e - a) / fps), 2) if iv else None}
            v1.append(it)
            if not iv:
                v2.append({**it, "kind": "top"})
            if a:
                cuts.append({"t": a, "bi": bi, "si": si, "fx": sh["fx"]})
    total = F(pos)

    # музыка подложкой по кругу, последний трек обрезается; у каждой мовы своя очередь (сдвиг)
    if music and s["music_per_lang"]:
        music = music[li % len(music):] + music[:li % len(music)]
    a2, t, i = [], 0, 0
    while music and t < total:
        p = music[i % len(music)]
        i += 1
        ln = F(probe(p)["duration"])
        if ln <= 0:
            break
        a2.append({"s": t, "e": min(t + ln, total), "path": p, "kind": "music"})
        t = a2[-1]["e"]

    # переходы: звук и оверлей по центру склейки
    a3, v3 = Lanes(), Lanes()
    for c in cuts:
        pr = fx.get(c["fx"]) or {}
        for p, lanes, k in ((pr.get("sound"), a3, "sfx"), (pr.get("overlay"), v3, "ovl")):
            if p:
                d = max(1, F(probe(p)["duration"]))
                a = max(0, c["t"] - d // 2)
                lanes.put({"s": a, "e": a + d, "path": p, "kind": k, "fx": c["fx"]})
    return {"name": lang["name"], "fps": fps, "total": total, "cuts": cuts,
            "tracks": {"V1": v1, "V2": v2, "V3": v3.tracks, "A1": a1, "A2": a2, "A3": a3.tracks}}


def to_xml(lay: dict, s: dict, render_dir: str) -> str:
    s = {**DEFAULTS, **s}
    x = Xml(lay["fps"])
    T = lay["tracks"]
    rendered = {}

    def photo(p):
        if p not in rendered:
            rendered[p] = render_photo(p, render_dir, s)
        return rendered[p]

    def vclip(it):
        if it["kind"] in ("photo", "top"):
            still = {"duration": (it["e"] - it["s"]) / x.fps, "width": W, "height": H}
            if it["kind"] == "photo":
                return x.clip({**still, "path": photo(it["path"])[0]}, it["s"], it["e"], fx=motion(100.0))
            return x.clip({**still, "path": photo(it["path"])[1]}, it["s"], it["e"],
                          fx=motion((100.0, 100.0 + s["zoom"]), it["e"] - it["s"]))
        info = probe(it["path"])
        sp = it.get("speed") or 100
        blend = "<compositemode>screen</compositemode>" if it["kind"] == "ovl" else ""
        return x.clip(info, it["s"], it["e"], fx=blend + motion(cover(info)) + (speed(sp) if abs(sp - 100) > 0.05 else ""),
                      dur=it["e"] - it["s"] if it["kind"] == "video" else None)

    def aclip(it, fx=""):
        return x.clip(probe(it["path"]), it["s"], it["e"], fx=fx, audio=True)

    stereo = lambda items: not items or any(probe(i["path"]).get("channels", 2) > 1 for i in items)
    videos = (track([vclip(i) for i in T["V1"]]) + track([vclip(i) for i in T["V2"]])
              + "".join(track([vclip(i) for i in tr]) for tr in T["V3"]))
    audios = (track([aclip(i) for i in T["A1"]], stereo(T["A1"]))
              + track([aclip(i, level(s["music_level"] / 100)) for i in T["A2"]], stereo(T["A2"]))
              + "".join(track([aclip(i) for i in tr], True) for tr in T["A3"]))
    vfmt = (f"<format><samplecharacteristics>{x.rate}<width>{W}</width><height>{H}</height><anamorphic>FALSE</anamorphic>"
            "<pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance></samplecharacteristics></format>")
    afmt = "<format><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics></format>"
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
            f'<sequence id="sequence-1"><name>{escape(lay["name"])}</name><duration>{lay["total"]}</duration>{x.rate}'
            f"<media><video>{vfmt}{videos}</video><audio><numOutputChannels>2</numOutputChannels>{afmt}{audios}</audio></media>"
            "</sequence></xmeml>\n")


def export(model: dict, music: list[str], fx: dict, s: dict, log=print) -> list[str]:
    root = model["root"]
    out_dir = os.path.join(root, "_premiere")
    os.makedirs(out_dir, exist_ok=True)
    done = []
    for li, lang in enumerate(model["langs"]):
        log(f"▶ Мова {lang['name']}: фото и XML")
        lay = layout(lang, li, music, fx, s)
        path = os.path.join(out_dir, f"{lang['name']}.xml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(to_xml(lay, s, os.path.join(root, "_render")))
        log(f"  {lang['name']}: {len(lay['tracks']['V1'])} кадров, {lay['total'] / lay['fps']:.1f} c")
        done.append(path)
    return done


def proxy_path(path: str, root: str, h: int) -> str:
    name = f"{os.path.splitext(os.path.basename(path))[0]}_{hashlib.md5(os.path.abspath(path).encode()).hexdigest()[:8]}.mp4"
    return os.path.join(root, "_render", "proxy", str(h), name)


def proxy(path: str, root: str, h: int) -> str:
    """Лёгкая копия видео для превью (как пониженное качество в AE): h px по высоте, ключ каждые 10 кадров —
    чтобы перемотка на склейку не тормозила. Без звука: декодеры превью и так muted. Кеш в _render/proxy/<h>."""
    out = proxy_path(path, root, h)
    if os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(path):
        return out
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".part.mp4"
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-vf", f"scale=-2:{h}", "-c:v", "libx264", "-preset", "ultrafast",
                        "-crf", "28", "-g", "10", "-pix_fmt", "yuv420p", "-an", tmp], capture_output=True, creationflags=NOWIN)
    if r.returncode:
        raise RuntimeError(f"ffmpeg не сделал прокси {path}: {r.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    os.replace(tmp, out)
    return out


def thumb(path: str, root: str) -> str:
    """Превью кадра для таймлайна (jpg высотой 90 px), кешируется в _render/thumbs."""
    d = os.path.join(root, "_render", "thumbs")
    out = os.path.join(d, re.sub(r"[^\w.-]+", "_", os.path.relpath(path, root)) + ".jpg")
    if not os.path.isfile(out) or os.path.getmtime(out) < os.path.getmtime(path):
        os.makedirs(d, exist_ok=True)
        if kind(path) == "image":
            im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
            im.thumbnail((320, 90))
            im.save(out, quality=80)
        else:
            t = min(1.0, probe(path)["duration"] / 2)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                            "-vf", "scale=-2:90", out], capture_output=True, creationflags=NOWIN)
    return out
