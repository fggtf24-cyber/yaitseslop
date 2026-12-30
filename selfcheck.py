"""Самопроверка: генерит тестовые исходники через ffmpeg, собирает XML и проверяет тайминги. python selfcheck.py"""
import os
import json
import io
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import unquote

from PIL import Image

import core
import app
import stocks
import update

tmp = tempfile.mkdtemp(prefix="slop_")
ff = lambda *a: subprocess.run(["ffmpeg", "-v", "error", "-y", *a], check=True)
for lang in ("1", "2"):
    ch = os.path.join(tmp, "src", lang, "0")
    os.makedirs(ch)
    ff("-f", "lavfi", "-i", "testsrc=size=3840x2160:rate=25:duration=6", os.path.join(ch, "1.mp4"))
    Image.new("RGB", (800, 1200), "orange").save(os.path.join(ch, "2.jpg"))
    ff("-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=4", os.path.join(ch, "3.mp4"))
    ff("-f", "lavfi", "-i", "sine=f=220:duration=20", "-ac", "2", os.path.join(tmp, "src", lang, "озвучка.mp3"))
mus = [os.path.join(tmp, f"m{i}.mp3") for i in range(2)]
for m in mus:
    ff("-f", "lavfi", "-i", "sine=f=440:duration=7", m)
pr = os.path.join(tmp, "fx", "whoosh")
os.makedirs(pr)
ff("-f", "lavfi", "-i", "sine=f=880:duration=1", os.path.join(pr, "whoosh.wav"))

fx = {p["name"]: p for p in core.presets(os.path.join(tmp, "fx"))}
model = core.analyze(os.path.join(tmp, "src"), list(fx))
assert [sh["fx"] for sh in model["langs"][0]["blocks"][0]["shots"]] == ["", "whoosh", "whoosh"]  # у первого кадра склейки нет
# переходы: случайно — без двух одинаковых подряд, по порядку — по кругу
seq = core.assign_fx(300, ["a", "b", "c"])
assert all(x != y for x, y in zip(seq, seq[1:])) and set(seq) == {"a", "b", "c"}
assert core.assign_fx(5, ["a", "b"], "order") == ["a", "b", "a", "b", "a"] and core.assign_fx(3, ["a"]) == ["a"] * 3
out = core.export(model, mus, fx, {"photo_pct": 0})  # быстрый XML со скоростью в Premiere
assert len(out) == 3 and out[2].endswith("все языки.xml"), out
# общий XML: обе секвенции в одном проекте, id у каждой свои
allx = ET.parse(out[2]).getroot()
assert len(allx.findall("project/children/sequence")) == 2
ids = [e.get("id") for e in allx.iter() if e.tag in ("clipitem",) or (e.tag == "file" and e.find("pathurl") is not None)]
assert len(ids) == len(set(ids)), "id повторяются"
seq = ET.parse(out[0]).getroot().find("sequence")
assert int(seq.findtext("duration")) == 500, seq.findtext("duration")  # 20 c озвучки × 25 к/с
for tr in seq.iter("track"):
    ends = [(int(c.findtext("start")), int(c.findtext("end"))) for c in tr.findall("clipitem")]
    assert all(b[0] >= a[1] for a, b in zip(ends, ends[1:])), ("клипы налезают", ends)
vt = seq.find("media/video").findall("track")
assert int(vt[0].findall("clipitem")[-1].findtext("end")) == 500  # видео закрывает всю озвучку
# 1.mp4 6c + 3.mp4 4c должны растянуться в 20 − 5 (фото) = 15 c → скорость 66.67 %
sp = [float(p.findtext("value")) for p in seq.iter("parameter") if p.findtext("parameterid") == "speed"]
assert all(abs(v - 66.67) < 0.5 for v in sp) and len(sp) == 2, sp
sc = [p for p in vt[0].iter("parameter") if p.findtext("parameterid") == "scale"]
assert abs(float(sc[0].findtext("value")) - 50) < 0.01  # 4K → Full HD
kf = vt[1].find("clipitem").findall(".//keyframe")
assert [float(k.findtext("value")) for k in kf] == [50.0, 105.0]  # наезд: 50 % кадра → 105 %
# аудио как экспортирует Premiere: стерео-озвучка — две дорожки L/R, моно-музыка и моно-звук перехода — по одной
at = seq.find("media/audio").findall("track")
assert len(vt) == 3 and [t.get("premiereTrackType") for t in at] == ["Stereo", "Stereo", "Mono", "Mono"], [t.attrib for t in at]
assert [c.findtext("sourcetrack/trackindex") for c in (at[0].find("clipitem"), at[1].find("clipitem"))] == ["1", "2"]
assert len(at[3].findall("clipitem")) == 2  # 2 склейки
# замедленный сток: in/out — кадры после смены скорости, а в исходнике занято 6 c (pproTicksOut)
c0 = vt[0].find("clipitem")
assert int(c0.findtext("out")) == 225 and abs(int(c0.findtext("pproTicksOut")) / core.TICKS - 6) < 0.05, c0.findtext("pproTicksOut")
files = {f.get("id"): f for f in seq.iter("file") if f.find("pathurl") is not None}
assert files[c0.find("file").get("id")].findtext("duration") == "150"
assert all(f.findtext("duration") == "500" for f in files.values() if f.findtext("name").endswith((".png", "_bg.jpg")))
# правка: удалили фото — два видео сами растягиваются на все 20 c озвучки (6+4 → 20 = 50 %)
lang = model["langs"][0]
del lang["blocks"][0]["shots"][1]
lay = core.layout(lang, 0, mus, fx, {})
assert lay["total"] == 500 and [i["speed"] for i in lay["tracks"]["V1"]] == [50.0, 50.0], lay["tracks"]["V1"]
assert not lay["tracks"]["V2"] and len(lay["cuts"]) == 1
lang["blocks"][0]["shots"][1]["fx"] = ""  # склейка без перехода
assert not core.layout(lang, 0, mus, fx, {})["tracks"]["A3"]
# у языка 2 музыка начинается со второго трека
assert core.layout(model["langs"][1], 1, mus, fx, {})["tracks"]["A2"][0]["path"] == mus[1]
# переход = одно видео со звуком внутри (засветы на чёрном): звук берётся из него же, видео — Screen
g = os.path.join(tmp, "fx", "burn")
os.makedirs(g)
ff("-f", "lavfi", "-i", "color=black:size=1920x1080:duration=1.2", "-f", "lavfi", "-i", "sine=f=600:duration=1.2",
   "-shortest", os.path.join(g, "burn.mp4"))
fx = {p["name"]: p for p in core.presets(os.path.join(tmp, "fx"))}
assert fx["burn"]["sound"] == fx["burn"]["overlay"], fx["burn"]
lang["blocks"][0]["shots"][1]["fx"] = "burn"
lay = core.layout(lang, 0, mus, fx, {})
assert len(lay["tracks"]["A3"][0]) == 1 and len(lay["tracks"]["V3"][0]) == 1
xml = core.to_xml(lay, {}, os.path.join(tmp, "src", "_render"))
linked = ET.fromstring(xml).findall(".//clipitem[link]")
assert len(linked) >= 2
assert all({ref.text for ref in clip.iter("linkclipref")} == {x.get("id") for x in linked} for clip in linked)
# своя громкость пресета прибавляется к общей и не затирает кадр склейки
core.set_preset(os.path.join(tmp, "fx"), "burn", "cut", 0.3)
core.set_preset(os.path.join(tmp, "fx"), "burn", "db", -6)
fx = {p["name"]: p for p in core.presets(os.path.join(tmp, "fx"))}
assert fx["burn"]["cut"] == 0.3 and fx["burn"]["db"] == -6
x2 = core.to_xml(core.layout(lang, 0, mus, fx, {"sfx_db": -3}), {"sfx_db": -3}, os.path.join(tmp, "src", "_render"))
# громкость перехода вшита в отдельный wav (Audio Levels в Premiere больше +12 не даёт), фильтра громкости на A3 нет
a3 = ET.fromstring(x2.split(chr(10), 2)[2]).find("sequence/media/audio").findall("track")[-1]
u = a3.find("clipitem/file/pathurl").text
assert u.endswith("_-9.0dB.wav") and a3.find(".//filter") is None, u
core.set_preset(os.path.join(tmp, "fx"), "burn", "db", 20)
fx = {p["name"]: p for p in core.presets(os.path.join(tmp, "fx"))}
assert "_+17.0dB.wav" in core.to_xml(core.layout(lang, 0, mus, fx, {"sfx_db": -3}), {"sfx_db": -3}, os.path.join(tmp, "src", "_render"))
assert xml.count("<compositemode>screen</compositemode>") == 1
# склейку сдвинули руками: кадр держит свою длину, остальные подгоняются под остаток озвучки
# длина фото в % от среднего стока: 85 % → фото = 0.85·20/(2 + 0.85) ≈ 5.96 c, средний сток ≈ 7.02 c
lens = core.fit([6, 5, 4], [True, False, True], 20, 5, None, 85)
assert abs(sum(lens) - 20) < 1e-9 and abs(lens[1] / ((lens[0] + lens[2]) / 2) - 0.85) < 1e-9, lens
assert core.fit([6, 5], [True, False], None, 5, None, 50)[1] == 3.0  # без озвучки — от натуральной длины стока
assert core.fit([5, 5], [False, False], 20, 5, None, 85) == [10.0, 10.0]  # одни фото — делят озвучку поровну
lens = core.fit([6, 5, 4], [True, False, True], 20, 5, [None, 7.0, None])
assert abs(sum(lens) - 20) < 1e-9 and lens[1] == 7.0, lens
assert core.fit([6, 4], [True, True], 20, 5, [12.0, 8.0]) == [12.0, 8.0]
lang["blocks"][0]["shots"][0]["len"] = 12.0
assert core.layout(lang, 0, mus, fx, {})["tracks"]["V1"][0]["e"] == 300  # 12 c × 25 к/с
# прокси для превью качества ¼: 4K → 270p, кешируется
src4k = os.path.join(tmp, "src", "1", "0", "1.mp4")
px = core.proxy(src4k, os.path.join(tmp, "src"), 270)
assert core.probe(px)["height"] == 270 and core.proxy(src4k, os.path.join(tmp, "src"), 270) == px
# вкладка «Стоки» (бывший sorter.py) — без сети: Pexels подменяем
real_search, real_download = stocks.search, stocks.download
fake = [{"duration": d, "video_files": [{"width": 3840, "height": 2160, "link": f"4k{d}"}, {"width": 1920, "height": 1080, "link": f"hd{d}"}]}
        for d in (5, 20, 30)]
stocks.search = lambda q, key: fake
stocks.download = lambda url, path, stop=None: open(path, "w").write(url)
mat = os.path.join(tmp, "mat")
os.makedirs(mat)
Image.new("RGB", (10, 10)).save(os.path.join(mat, "фото.jpg"))
story = os.path.join(tmp, "нотебук.txt")
open(story, "w", encoding="utf-8").write("### Вступ\n**Пошуковий запит:** `night city`\n**Файл:** фото.jpg\n**Глава 1**\n| Пошуковий запит | rain |\n")
dst = os.path.join(tmp, "стоки")
r = stocks.run(story, mat, dst, "k", 3, 15, 1920, log=lambda m: None)
assert r["chapters"] == 2 and r["stocks"] == 6 and r["files"] == 1, r
links = [open(os.path.join(dst, str(li), "0", "1.mp4")).read() for li in (1, 2, 3)]
assert links == ["hd20", "hd30", "hd5"], links  # сначала длинные (от 15 c), не хватило — короткий; Full HD, а не 4K
assert os.path.isfile(os.path.join(dst, "2", "0", "2.jpg")) and os.path.isfile(os.path.join(dst, "3", "1", "1.mp4"))
assert stocks.run(story, mat, dst, "k", 3, 15, 0, log=lambda m: None)["skipped"] == 6  # повторный запуск не качает заново
assert len(core.scan(dst)) == 3  # Сборка видит три языка
stocks.search, stocks.download = real_search, real_download
# имя секвенции — по папке озвучки; одинаковые имена не затирают друг друга
vd = os.path.join(tmp, "пол")
os.makedirs(vd)
ff("-f", "lavfi", "-i", "sine=f=220:duration=3", os.path.join(vd, "001.mp3"))
L = core.scan(os.path.join(tmp, "src"), {os.path.join(tmp, "src", "1"): vd})
assert [l["name"] for l in L] == ["ПОЛ", "2"], [l["name"] for l in L]
L = core.scan(os.path.join(tmp, "src"), {os.path.join(tmp, "src", "1"): vd, os.path.join(tmp, "src", "2"): vd})
assert [l["name"] for l in L] == ["ПОЛ (1)", "ПОЛ (2)"], [l["name"] for l in L]
# тень: угол 180° — падает влево от фото, справа её нет
bgp, topp = core.render_photo(os.path.join(tmp, "src", "1", "0", "2.jpg"), os.path.join(tmp, "r_sh"), {**core.DEFAULTS, "shadow_angle": 180, "shadow_dist": 40, "shadow_blur": 0})
al = Image.open(topp).getchannel("A")
bb = Image.open(topp).getbbox()
assert al.getpixel((bb[0] + 5, 540)) > 0 and al.getpixel((bb[2] - 5, 540)) == 255  # слева тень, справа само фото
# Солид для обоих типов клипа
L2 = model["langs"][1]
rd = os.path.join(tmp, "src", "_render")
root_x = ET.fromstring(core.to_xml(core.layout(L2, 1, mus, fx, {}), {}, rd).split(chr(10), 2)[2])
vts = root_x.findall("sequence/media/video/track")
assert [t.get("MZ.TrackName") for t in vts][:2] == ["VIDEO 1", "VIDEO 2"]
assert [t.get("MZ.TrackName") for t in root_x.findall("sequence/media/audio/track")][:3] == ["VO 1", "VO 1", "MUSIC 1"]
lastv = vts[0].findall("clipitem")[-1]
assert vts[-1].get("MZ.TrackName") == "FADE"
assert [float(k.findtext("value")) for k in vts[-1].iter("keyframe")] == [0, 100]
mus_last = root_x.findall("sequence/media/audio/track")[2].findall("clipitem")[-1].find("file/pathurl")
mus_last = mus_last.text if mus_last is not None else ""
assert "fade2.00.wav" in mus_last, mus_last
# фото последним — сверху чёрный солид 0 → 100 %
L3 = {**L2, "blocks": [{**L2["blocks"][0], "shots": [L2["blocks"][0]["shots"][i] for i in (0, 2, 1)]}]}
vts = ET.fromstring(core.to_xml(core.layout(L3, 1, mus, fx, {}), {}, rd).split(chr(10), 2)[2]).findall("sequence/media/video/track")
assert vts[-1].get("MZ.TrackName") == "FADE" and [float(k.findtext("value")) for k in vts[-1].iter("keyframe")] == [0.0, 100.0]
assert not [p for p in vts[0].iter("parameter") if p.findtext("parameterid") == "opacity"]  # сток в середине не гаснет
# Кадры разных форматов и размеров доходят до XML по одному пути. Premiere нужны только JPG и PNG.
photos = Path(tmp, "проверка фото", "язык", "1")
photos.mkdir(parents=True)
for i, (ext, fmt) in enumerate([("AVIF", "AVIF"), ("webp", "WEBP"), ("Jfif", "JPEG")], 1):
    p = photos / f"{i}.{ext}"
    Image.new("RGB", (240, 135), "green").save(p, format=fmt)
    assert core.kind(str(p)) == "image"
    with Image.open(core.thumb(str(p), str(photos.parents[1]))) as th:
        assert th.size == (160, 90)
photo_model = core.analyze(str(photos.parents[1]), [])
assert len(photo_model["langs"][0]["blocks"][0]["shots"]) == 3
photo_xml = ET.parse(core.export(photo_model, [], {}, {})[0])
assert len(photo_xml.findall(".//file/pathurl")) == 7
assert all(el.text.endswith((".jpg", ".png")) for el in photo_xml.findall(".//file/pathurl"))
for clip in photo_xml.findall("sequence/media/video/track")[1].findall("clipitem"):
    assert [(k.findtext("when"), k.findtext("value")) for k in clip.iter("keyframe")] == [("0", "50.00"), ("124", "105.00")]

# У прозрачной картинки тень повторяет форму объекта, а в Premiere остаётся альфа-канал.
for fmt in ("AVIF", "WEBP"):
    path = str(photos / ("alpha." + fmt.lower()))
    cutout = Image.new("RGBA", (256, 144), (255, 0, 0, 0))
    cutout.paste((0, 240, 0, 255), (96, 36, 160, 108))
    cutout.save(path, format=fmt)
    assert Path(core.thumb(path, str(photos.parents[1]))).is_file()
    _, layer = core.render_photo(path, str(photos.parents[1] / "_render"), core.DEFAULTS)
    with Image.open(layer) as im:
        assert im.getpixel((im.width // 2, im.height // 2))[3] == 255 and im.getpixel((450, 450))[3] == 0

# Новая подготовка Full HD. В исходнике 1 с картинки и 2 с звука — масштабировать нужно именно картинку.
qc = Path(tmp, "клипы")
qc.mkdir()
short = str(qc / "1.mp4")
ff("-f", "lavfi", "-i", "testsrc2=size=480x640:rate=30:duration=1", "-f", "lavfi", "-i",
   "sine=f=440:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", short)
assert core.probe(short)["duration"] == 1
short_lang = {"name": "qc", "blocks": [{"voice": None, "shots": [{"path": short, "fx": "", "len": 2.4}]}]}
short_model = {"langs": [short_lang], "root": str(qc)}
with patch.object(core, "fullhd_clip", side_effect=AssertionError("лишнее перекодирование")):
    fast = ET.parse(core.export(short_model, [], {}, {})[0])
    assert unquote(fast.findtext(".//file/pathurl")).endswith("/1.mp4")
doc = Path(core.export(short_model, [], {}, {"premiere_fullhd": True})[0])
assert doc.stem == "qc NO VOICE"
assert ET.parse(doc).findtext("sequence/name") == doc.stem
clip = ET.parse(doc).find("sequence/media/video/track/clipitem")
assert [int(clip.findtext(k)) for k in ("duration", "end", "out", "file/duration")] == [60] * 4
assert int(clip.findtext("pproTicksOut")) == int(2.4 * core.TICKS)
assert clip.findtext("file/media/video/samplecharacteristics/width") == "1920"
assert clip.findtext("file/media/video/samplecharacteristics/height") == "1080"
assert not list(clip.iter("effectid"))
copy = core.fullhd_clip(short, str(qc / "_render"), 60, 25)
assert copy != short
assert core._matches_fullhd(core.probe(copy), 60, 25)
assert "channels" not in core.probe(copy)
stamp = os.stat(copy).st_mtime_ns
assert core.fullhd_clip(short, str(qc / "_render"), 60, 25) == copy and os.stat(copy).st_mtime_ns == stamp
assert core.fullhd_clip(copy, str(qc / "_render"), 60, 25) == copy
assert core.fullhd_clip(short, str(qc / "_render"), 11, 25) != copy
# В 10-битном видео после обрезки до 16:9 левый отступ равен 9 пикселям.
# Проверяем цвет и длину изображения, когда звук в MKV вдвое длиннее видео.
ten = str(qc / "10bit.mkv")
ff("-f", "lavfi", "-i", "color=c=red:size=800x440:rate=25:duration=1", "-f", "lavfi", "-i",
   "sine=f=119:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p10le", ten)
assert core.probe(ten)["duration"] == 1 and core.probe(ten)["audio_duration"] >= 2
hd10 = core.fullhd_clip(ten, str(qc), 15, 25)
red, green, blue = subprocess.check_output(["ffmpeg", "-v", "error", "-i", hd10, "-vf", "scale=1:1",
                                            "-pix_fmt", "rgb24", "-frames:v", "1", "-f", "rawvideo", "-"])
assert red > 230 and max(green, blue) < 20, (red, green, blue)
stopped = threading.Event()
stopped.set()
original_xml = doc.read_bytes()
try:
    core.export(short_model, [], {}, {}, stop=stopped)
    raise AssertionError("отмена экспорта не сработала")
except core.ExportCancelled:
    assert doc.read_bytes() == original_xml

# Стоп прокси при реальном перекодировании. Завершённый файл остаётся, временный удаляется,
# очередь останавливается, опоздавшие команды не могут остановить следующее качество.
with patch.object(app, "HERE", str(qc)), patch.object(app, "SETTINGS", str(qc / "ui-settings.json")), \
     patch.object(app, "PRESETS", str(qc / "presets")), patch.object(app, "media_server", return_value=0), \
     patch.object(app.webview, "windows", [Mock()]):
    api = app.Api()
    api.s["root"] = str(qc)
    api.edit(short_model, 0)
    edit_file = qc / "_premiere" / "edit.json"
    saved_edit = edit_file.read_bytes()
    try:
        api.edit(photo_model, 0)
        raise AssertionError("чужой монтаж попал в папку проекта")
    except ValueError:
        assert edit_file.read_bytes() == saved_edit
    with patch.object(os, "replace", side_effect=PermissionError("test")):
        try:
            api.edit(short_model, 0)
            raise AssertionError("ожидалась ошибка записи")
        except PermissionError:
            assert edit_file.read_bytes() == saved_edit and not list(edit_file.parent.glob("*.tmp"))
    cached = core.proxy(short, str(qc), 540)
    saved = Path(cached).read_bytes()
    src4k = str(Path(tmp, "src", "1", "0", "1.mp4"))
    next_clip = str(Path(tmp, "src", "1", "0", "3.mp4"))
    popen = subprocess.Popen
    active = []
    started, ended = threading.Event(), threading.Event()

    def cancel_during_encoding(*args, **kwargs):
        proc = popen(*args, **kwargs)
        active.append(proc)
        started.set()
        return proc

    def track_queue(*args, **kwargs):
        try:
            return make_proxy(*args, **kwargs)
        finally:
            ended.set()

    make_proxy = core.proxy
    api._export_stop = threading.Event()
    api._stop = threading.Event()
    with patch.object(subprocess, "Popen", cancel_during_encoding), patch.object(core, "proxy", track_queue):
        result = api.proxies([short, src4k, next_clip], 2, 1)
        assert result == {"ready": {short: cached}, "todo": 2}
        assert started.wait(10)
        api.stop_proxies(1)
        assert ended.wait(10) and len(active) == 1 and active[0].poll() is not None
    assert Path(cached).read_bytes() == saved and not Path(core.proxy_path(src4k, str(qc), 540)).exists()
    assert not list(qc.rglob("*.part.mp4")) and not api._export_stop.is_set() and not api._stop.is_set()
    assert api.proxies([short], 2, 2)["ready"][short] == cached
    api.stop_proxies(1)
    assert not api._pxstop.is_set()
    api.stop_proxies(3)
    assert api.proxies([next_clip], 2, 3) == {}
    api.set("theme", "light")
    api.set("language", "uk")
    assert app.load()["language"] == "uk" and app.load()["theme"] == "light"
    api.set("language", "ru")

    # Сначала озвучка в «Сборке», затем новая папка скачивания и «Открыть в Сборке».
    src = Path(tmp, "src")
    new = Path(tmp, "новые стоки")
    new.mkdir()
    vo2 = Path(tmp, "исп")
    vo2.mkdir()
    shutil.copyfile(mus[0], vo2 / "001.mp3")
    selected = [vd, str(vo2)]
    def voice_dirs(state):
        return [lang["voice_dir"] for lang in state["langs"]]

    vo3 = Path(tmp, "порт")
    vo3.mkdir()
    shutil.copyfile(mus[1], vo3 / "001.mp3")
    selected.append(str(vo3))
    api.s["root"] = ""
    with patch.object(api, "_dialog", side_effect=[[str(vo2)], [vd], [str(vo3)], [str(new)]]):
        assert api.pick_voice(1)["voice_slots"] == ["", str(vo2)]
        api.pick_voice(0)
        api.pick_voice(2)
        assert api.stock_pick("out")["voice_slots"] == selected
    assert api.use_root(str(new))["langs"] == []
    for language in ("группа10", "группа2", "группа1"):
        chapter = new / language / "0"
        chapter.mkdir(parents=True)
        shutil.copyfile(src / "1" / "0" / "2.jpg", chapter / "1.jpg")
    api = app.Api()  # перезапуск после скачивания
    assert voice_dirs(api.state()) == selected
    with patch.object(api, "_bg", side_effect=lambda job, callback: job(lambda _: None)):
        try:
            api.analyze()
            raise AssertionError("Сборка без девяти треков")
        except ValueError as exc:
            assert "трек" in str(exc)
        api.s["music"] = [shutil.copyfile(mus[0], os.path.join(tmp, f"song{i}.mp3")) for i in range(9)]
        api.analyze()
    rebuilt = api.state()["model"]
    assert [l["blocks"][0]["voice"] for l in rebuilt["langs"]] == [
        str(Path(vd, "001.mp3")), str(vo2 / "001.mp3"), str(vo3 / "001.mp3")]
    assert [Path(l["blocks"][0]["shots"][0]["path"]).parents[1].name for l in rebuilt["langs"]] == [
        "группа1", "группа2", "группа10"]
    assert api._allowed(str(vo2 / "001.mp3"))
    with patch.object(api, "_dialog", side_effect=[[str(src)], [str(new)]]):
        assert voice_dirs(api.pick_root()) == selected[:2]
        assert voice_dirs(api.pick_root()) == selected
    assert voice_dirs(api.clear_voice(0)) == [None, str(vo2), str(vo3)]
    assert app.load()["voices"][str(new / "группа1")] == vd
    assert api._allowed(str(Path(vd, "001.mp3")))
    assert voice_dirs(app.Api().state()) == [None, str(vo2), str(vo3)]
    # Настройки предыдущей версии: порядок выбора папок не меняет порядок строк.
    api.s.pop("voice_slots")
    api.s.update(root=str(src), voices={str(src / "2"): str(vo2), str(src / "1"): vd})
    assert api.state()["voice_slots"] == selected[:2]
    assert voice_dirs(api.use_root(str(new))) == selected[:2] + [None]

# Музыка заканчивается на коротком фрагменте второго трека. Уровень в точке смены должен совпадать.
tone = str(qc / "тон.wav")
ff("-f", "lavfi", "-i", "aevalsrc=0.25:s=48000:d=2", "-c:a", "pcm_s16le", tone)
part1 = core.bake_fade(tone, 2, 1, str(qc), 2.4)
part2 = core.bake_fade(tone, .4, 1, str(qc), .4)
def ends(path):
    with wave.open(path) as wav:
        data = wav.readframes(wav.getnframes())
        return int.from_bytes(data[:2], "little", signed=True), int.from_bytes(data[-2:], "little", signed=True)
start, mid1 = ends(part1)
mid2, end = ends(part2)
assert start > mid1 > 0 and abs(mid1 - mid2) < 3 and end == 0, (start, mid1, mid2, end)
with patch.object(core, "probe", return_value={"duration": 30}):
    paths = [f"song{i}.mp3" for i in range(9)]
    cfg = {"audio_levels": {paths[6]: -5}, "crossfade_sec": 4}
    def timeline_music(seconds):
        block = {"voice": None, "shots": [{"path": short, "fx": "", "len": seconds}]}
        return core.layout({"blocks": [block], "name": "3"}, 2, paths, {}, cfg)["tracks"]["A2"]
    assert len(timeline_music(50)) == 1
    first, second = timeline_music(51)
    assert first["db"] == -5 and first["path"] == paths[6] and second["path"] == paths[7]
    assert first["out"] == second["in"] == first["e"] - second["s"] == 100
    assert first["lane"] != second["lane"]
    cfg["crossfade_sec"] = 100
    assert timeline_music(52)[0]["out"] == 375
assert ends(core.bake_fade(tone, 2, 0, str(qc), intro=.5, outro=.5)) == (0, 0)

bad = qc / "9.unknown"
bad.write_bytes(b"broken")
try:
    core.validate_media(str(bad), str(qc))
    raise AssertionError("Неизвестный формат принят")
except core.MediaError as exc:
    assert exc.path == str(bad)
# Исключения только вручную. Ни поиск, ни загрузка не добавляют строк в список. API и сеть подменены.
db_path = os.path.join(tmp, "выбор.sqlite3")
db = stocks.Exclusions(db_path)
assert db.add_text("42, https://www.pexels.com/ru-ru/video/foo-42/; #0077 bad 1.mp4") == {
    "added": 2, "duplicates": 1, "invalid": ["bad", "1.mp4"]}
assert stocks.pexels_id("https://videos.pexels.com/video-files/123/123-hd_1920_1080_30fps.mp4") == "123"
assert not stocks.pexels_id("https://notpexels.com/video/456/") and not stocks.pexels_id("1.mp4")
assert len(stocks.Exclusions(db_path).rows()) == 2  # перезапуск
def caption(vid):
    return next(row["title"] for row in stocks.Exclusions(db_path).rows() if row["key"] == f"id:{vid}")
assert caption(42) == "Foo" and not caption(77)
assert stocks.video_title({"url": "https://www.pexels.com/video/night-city-55/"}) == "Night city"
assert stocks.video_title({"url": "https://www.pexels.com/video/55/", "tags": ["city", "river"]}) == "city, river"
assert not stocks.video_title({"url": "https://videos.pexels.com/video-files/55/55-hd_1920_1080_30fps.mp4"})
with patch.object(stocks, "urlopen", return_value=io.BytesIO(
        b'{"id":77,"url":"https://www.pexels.com/video/snowy-hills-77/"}')) as request:
    assert not db.lookup_title("id:999", "test") and not db.lookup_title("id:77", "")
    assert db.lookup_title("id:77", "test") == "Snowy hills"
    assert request.call_args.args[0].full_url == "https://api.pexels.com/v1/videos/videos/77"
    assert db.lookup_title("id:77", "test") == caption(77) == "Snowy hills" and request.call_count == 1
    assert db.rename("id:77", '  Зима,  "горы"  ') == 'Зима, "горы"'
    assert db.add_text("https://www.pexels.com/video/other-77/")["duplicates"] == 1
    assert db.lookup_title("id:77", "test") == caption(77) == 'Зима, "горы"' and db.blocked("77")
    assert db.rename("id:77", "") == "Snowy hills" and request.call_count == 1
    assert not db.rename("id:5555", "other") and not db.blocked("5555")
old = Path(tmp, "переименованное.mp4")
old.write_bytes(b"same footage")
assert db.add_files([str(old), str(old)])["added"] == 1
assert any(r["key"].startswith("file:") for r in db.rows())
seen = []
def search_result(vid):
    return {"id": vid, "duration": 20, "video_files": [
        {"id": vid + 100, "width": 1920, "link": f"{vid}-hd"},
        {"id": vid + 200, "width": 3840, "link": f"{vid}-4k"}]}
def mock_fetch(url, path, stop=None):
    seen.append(url)
    Path(path).write_bytes(b"same footage" if url.startswith("90-") else url.encode())
    return stocks.file_digest(path)
story1 = Path(tmp, "поиск.txt")
story1.write_text("### Вступ\n**Пошуковий запит:** лес\n", encoding="utf-8")
def grab(dest, results, w=1920):
    with patch.object(stocks, "search", return_value=[search_result(i) for i in results]), patch.object(stocks, "download", mock_fetch):
        return stocks.run(str(story1), "", str(Path(tmp, dest)), "unused", 1, 15, w, log=lambda _: None, exclusions=db)
assert grab("run1", [42, 77, 90, 91])["excluded"] == 3
assert seen == ["90-hd", "91-hd"] and len(db.rows()) == 3
used = Path(tmp, "run1/1/0/1.mp4")
assert used.read_bytes() == b"91-hd"
assert grab("run2", [91])["stocks"] == 1 and len(db.rows()) == 3
assert db.add_files([str(used)])["added"] == 1 and db.blocked("91")
assert caption(91) == "лес"  # При отсутствии подписи у Pexels используем запрос из сценария.
assert grab("run3", [91, 92], 0)["excluded"] == 1 and seen[-1] == "92-4k"
assert grab("run4", [42, 77, 91])["unfilled"] == 1 and not Path(tmp, "run4/1/0/1.mp4").exists()
assert grab("run1", [92])["skipped"] == 1 and used.read_bytes() == b"91-hd"
db.remove("id:91")
assert grab("run5", [91], 0)["stocks"] == 1 and seen[-1] == "91-4k"
assert old.read_bytes() == b"same footage"
with patch.object(stocks, "PER_PAGE", 2), patch.object(stocks, "download", mock_fetch), patch.object(
        stocks, "search", side_effect=lambda q, k, page=1: [search_result(i) for i in ([42, 77] if page == 1 else [101])]):
    r = stocks.run(str(story1), "", str(Path(tmp, "run6")), "unused", 1, exclusions=db)
    assert r["stocks"] == 1 and r["excluded"] == 2 and seen[-1] == "101-hd"
assert not list(Path(tmp).rglob("*.part"))

with patch.object(stocks, "download", mock_fetch), patch.object(stocks, "search", return_value=[search_result(200)]):
    few = stocks.run(str(story1), "", str(Path(tmp,"unique")), "unused", 3, exclusions=db, log=lambda _: None)
    assert few["stocks"] == 1 and few["unfilled"] == 2

with patch.object(app, "HERE", str(qc)), patch.object(app, "SETTINGS", str(qc/"replace.json")), patch.object(app,"media_server",return_value=0):
    api = app.Api()
    project = Path(tmp, "replacement")
    for slot in ("1", "2"):
        chapter = project / slot / "0"
        chapter.mkdir(parents=True)
        shutil.copyfile(short, chapter / "1.mp4")
    api.s.update(root=str(project), pexels_key="unused")
    edit = core.analyze(str(project), [])
    api.edit(edit, 0)
    target = str(project / "1/0/1.mp4")
    other = project / "2/0/1.mp4"
    def replace_fetch(url, path, stop):
        shutil.copyfile(short if url=="210-hd" else copy, path)
        return stocks.file_digest(path)
    with patch.object(stocks, "download", replace_fetch), patch.object(stocks, "search", return_value=[search_result(210),search_result(211)]):
        assert target in api.replace_stock(0,0,0,target,"forest")
    assert Path(target).read_bytes() == Path(copy).read_bytes() and other.read_bytes() == Path(short).read_bytes()
    with patch.object(stocks, "search", return_value=[]):
        try:
            api.replace_stock(0,0,0,target,"missing")
            raise AssertionError("Пустая выдача не должна менять видео")
        except ValueError:
            assert Path(target).read_bytes() == Path(copy).read_bytes()

# Заголовки и команды сценария читаются независимо от языка окна.
for code, head, query, asset, ext, logtext in [
        ("en", "Chapter", "Search query", "File", "AVIF", "Chapter"),
        ("uk", "Розділ", "Пошуковий запит", "Файл", "webp", "Розділ"),
        ("ru", "Глава", "Поисковый запрос", "Файл", "Jfif", "Глава")]:
    core.LANGUAGE = code
    src = next(photos.glob("*." + ext))
    story1.write_text(f"### {head} 1\n**{query}:** sky\n**{asset}:** {src.name}\n", encoding="utf-8")
    messages = []
    with patch.object(stocks, "download", mock_fetch), patch.object(stocks, "search", return_value=[search_result(106)]) as find:
        r = stocks.run(str(story1), str(photos), str(Path(tmp, code)), "unused", 1, exclusions=db, log=messages.append)
        find.assert_called_once_with("sky", "unused")
    assert logtext in messages[0] and r["chapters"] == r["files"] == r["stocks"] == 1
    assert Path(tmp, code, "1", "0", "2." + ext).read_bytes() == src.read_bytes()
    core.analyze(str(photos.parents[1]), [], log=messages.append)
    assert {"en": "reading files", "uk": "читаю файли", "ru": "читаю файлы"}[code] in messages[-2]
    with patch.object(stocks, "search", side_effect=AssertionError("поиск после остановки")):
        assert stocks.run(str(story1), "", tmp, "unused", 1, stop=stopped, log=messages.append)["cancelled"]
core.LANGUAGE = "ru"

import lumean
script = Path(tmp, "voice-test.txt")
script.write_text("A\n\nB", encoding="utf-8")
fake_order = {"data": {"id": "test", "status": "completed", "items": [
    {"paragraph_index": n, "result_file": {"url": f"https://example.test/{n}.mp3"}} for n in range(2)]}}
for mode in (True, False):
    items = [dict(slot=0, label="PL", text_path=str(script), template_id="tpl", paragraph_mode=mode)]
    with patch.object(lumean, "wallet_info", return_value=dict(eur_per_lmc=1, balance_lmc=5, balance_eur=5, tokens_remaining=1)), \
         patch.object(lumean, "_req", side_effect=[{"data": {"summary": {"cost_lmc": 1}}}, fake_order]) as requests, \
         patch.object(lumean, "_download_bytes", return_value=Path(mus[0]).read_bytes()):
        lumean.estimate_batch("test", items)
        result = lumean.generate_batch("test", items, str(Path(tmp, "voices")), log=lambda _: None)
        assert not result["failed"], result
        assert [call.args[3]["config_override"]["generation_mode"] for call in requests.call_args_list] == [
            "paragraph" if mode else "default"] * 2
        original = Path(result["voice_folders"]["0"])
        before = {p: p.read_bytes() for p in original.glob("*")}
        split = lumean.resplit_batch([dict(items[0], voice_dir=str(original))], log=lambda _: None)
        assert not split["failed"] and split["done"][0]["voice_dir"] != str(original), split
        assert before and all(p.read_bytes() == data for p, data in before.items())

# Автономный снимок установщика, откат с проверкой на сбой при замене и сохранность пользовательских данных.
install = Path(tmp, "откат")
install.mkdir()
for rel in update.FILES:
    target = install / rel
    target.parent.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(Path(update.ROOT, rel), target)
ver = install / "version.txt"
ver.write_text("1.4.0", encoding="utf-8")
appfile = install / "app.py"
appfile.write_text("# old version", encoding="utf-8")
files = {"settings.json": json.dumps({"theme": "dark", "language": "uk"}).encode(),
         "presets/demo/preset.json": b'{"db": 1}', "stock-exclusions.sqlite3": Path(db_path).read_bytes(),
         "project/_premiere/edit.json": b'{"langs": []}'}
for rel, content in files.items():
    (install / rel).parent.mkdir(exist_ok=True, parents=True)
    (install / rel).write_bytes(content)
snapshot = Path(tmp, "snapshot.py")
shutil.copyfile(Path(update.ROOT, "update.py"), snapshot)
subprocess.run([sys.executable, "-S", str(snapshot), "--backup", str(install), "1.5.0"], check=True)
ver.write_text("1.5.0", encoding="utf-8")
appfile.write_text("# new version", encoding="utf-8")
replace_file = os.replace
def locked(a, b):
    if Path(b) == install / "core.py":
        raise PermissionError("test")
    replace_file(a, b)

with patch.object(update, "ROOT", str(install)), patch.object(update, "installed", return_value=True):
    assert update.rollback_versions() == ["1.4.0"]
    # При обновлении из старого приложения нет архива. Подменённые файлы нельзя применять.
    with patch.object(update, "_archives", return_value={}), patch.object(update, "_github_files",
            return_value={name: b"bad" for name in update.FILES}):
        assert update.downloadable_rollback() == "1.4.0"
        try:
            update.rollback("1.4.0")
            raise AssertionError("откат без проверки файлов")
        except ValueError:
            assert update.version() == "1.5.0" and appfile.read_bytes() == b"# new version"
    with patch.object(os, "replace", locked):
        try:
            update.rollback("1.4.0")
            raise AssertionError("ожидалась ошибка замены")
        except PermissionError:
            assert update.version() == "1.5.0" and appfile.read_bytes() == b"# new version"
    update.rollback("1.4.0")
    assert update.version() == "1.4.0" and appfile.read_bytes() == b"# old version"
    assert not update.rollback_versions() and (install / "rollback/1.5.0.zip").is_file()
    assert all((install / rel).read_bytes() == content for rel, content in files.items())
print("OK", out)
