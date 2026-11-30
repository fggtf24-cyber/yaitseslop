"""Самопроверка: генерит тестовые исходники через ffmpeg, собирает XML и проверяет тайминги. python selfcheck.py"""
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from PIL import Image

import core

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
out = core.export(model, mus, fx, {"photo_pct": 0})  # старые проверки — фото держат 5 c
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
assert len(vt) == 2 and [t.get("premiereTrackType") for t in at] == ["Stereo", "Stereo", "Mono", "Mono"], [t.attrib for t in at]
assert [c.findtext("sourcetrack/trackindex") for c in (at[0].find("clipitem"), at[1].find("clipitem"))] == ["1", "2"]
assert len(at[3].findall("clipitem")) == 2  # 2 склейки
# замедленный сток: in/out — кадры после смены скорости, а в исходнике занято 6 c (pproTicksOut)
c0 = vt[0].find("clipitem")
assert int(c0.findtext("out")) == 225 and abs(int(c0.findtext("pproTicksOut")) / core.TICKS - 6) < 0.05, c0.findtext("pproTicksOut")
files = {f.get("id"): f for f in seq.iter("file") if f.find("pathurl") is not None}
assert files[c0.find("file").get("id")].findtext("duration") is None or not files[c0.find("file").get("id")].findtext("duration")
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
import stocks  # noqa: E402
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
# затухание в конце + имена дорожек: последний сток гаснет прозрачностью, музыка — вшитый fade-out
L2 = model["langs"][1]
rd = os.path.join(tmp, "src", "_render")
root_x = ET.fromstring(core.to_xml(core.layout(L2, 1, mus, fx, {}), {}, rd).split(chr(10), 2)[2])
vts = root_x.findall("sequence/media/video/track")
assert [t.get("MZ.TrackName") for t in vts][:2] == ["VIDEO 1", "VIDEO 2"]
assert [t.get("MZ.TrackName") for t in root_x.findall("sequence/media/audio/track")][:3] == ["VO 1", "VO 1", "MUSIC 1"]
lastv = vts[0].findall("clipitem")[-1]
assert [p.findtext("parameterid") for p in lastv.iter("parameter")][-1] == "opacity"
assert [float(k.findtext("value")) for k in lastv.iter("keyframe")][-2:] == [100.0, 0.0]
mus_last = root_x.findall("sequence/media/audio/track")[2].findall("clipitem")[-1].find("file/pathurl")
mus_last = mus_last.text if mus_last is not None else ""
assert "fade2.00.wav" in mus_last, mus_last
# фото последним — сверху чёрный солид 0 → 100 %
L3 = {**L2, "blocks": [{**L2["blocks"][0], "shots": [L2["blocks"][0]["shots"][i] for i in (0, 2, 1)]}]}
vts = ET.fromstring(core.to_xml(core.layout(L3, 1, mus, fx, {}), {}, rd).split(chr(10), 2)[2]).findall("sequence/media/video/track")
assert vts[-1].get("MZ.TrackName") == "FADE" and [float(k.findtext("value")) for k in vts[-1].iter("keyframe")] == [0.0, 100.0]
assert not [p for p in vts[0].iter("parameter") if p.findtext("parameterid") == "opacity"]  # сток в середине не гаснет
print("OK", out)
