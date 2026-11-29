"""Стоки по нотбуку — то же, что sorter.py: язык / глава / 1.mp4, 2.jpg…
Глава — строка с «Вступ»/«Глава» и ### или **; «Пошуковий запит: …» — сток с Pexels (у каждого языка свой вариант);
«Файл: …» — копия из папки материалов. Нумерация кадров сквозная внутри главы."""
from __future__ import annotations

import json
import os
import shutil
from urllib.parse import urlencode
from urllib.request import Request, urlopen

UA = {"User-Agent": "Mozilla/5.0"}  # Pexels режет запросы без браузерного User-Agent


def search(query: str, key: str) -> list[dict]:
    q = urlencode({"query": query, "per_page": 30, "orientation": "landscape"})
    with urlopen(Request(f"https://api.pexels.com/videos/search?{q}", headers={**UA, "Authorization": key}), timeout=30) as r:
        return json.load(r).get("videos", [])


def download(url: str, path: str, stop=None) -> None:
    tmp = path + ".part"
    with urlopen(Request(url, headers=UA), timeout=60) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            if stop and stop.is_set():
                break
            f.write(chunk)
    if stop and stop.is_set():
        os.remove(tmp)
        return
    os.replace(tmp, path)


def pick(videos: list[dict], n: int, min_dur: float) -> list[dict]:
    """n вариантов: сначала ролики от min_dur секунд, не хватило — добираем короткими, совсем мало — по кругу."""
    longs = [v for v in videos if v.get("duration", 0) >= min_dur]
    longs += [v for v in videos if v not in longs][:max(0, n - len(longs))]
    return [longs[i % len(longs)] for i in range(n)] if longs else []


def best_file(video: dict, max_w: int) -> dict:
    """Самый широкий файл, но не шире max_w (0 — без ограничения: 4K весит в разы больше, а в Full HD всё равно ужмётся)."""
    files = sorted(video["video_files"], key=lambda f: f.get("width") or 0, reverse=True)
    return next((f for f in files if max_w and (f.get("width") or 0) <= max_w), files[0])


def clean(line: str, word: str) -> str:
    return line.split(word)[-1].replace("**", "").replace(":", "").replace("|", "").strip().strip("`\"' ")


def run(story: str, materials: str, out: str, key: str, langs: int = 3, min_dur: float = 15, max_w: int = 1920,
        log=print, stop=None) -> dict:
    os.makedirs(out, exist_ok=True)
    with open(story, encoding="utf-8-sig") as f:
        lines = [l.strip() for l in f]
    ch, item, stats = -1, 1, {"stocks": 0, "files": 0, "skipped": 0, "missing": 0}
    for line in lines:
        if stop and stop.is_set():
            log("⏹ Остановлено")
            break
        if not line:
            continue
        if ("Вступ" in line or "Глава" in line) and ("###" in line or "**" in line):
            ch, item = ch + 1, 1
            for li in range(1, langs + 1):
                os.makedirs(os.path.join(out, str(li), str(ch)), exist_ok=True)
            log(f"\n📁 Глава {ch}")
            continue
        if ch < 0:
            continue
        if "Пошуковий запит" in line:
            query = clean(line, "Пошуковий запит")
            if not query:
                continue
            paths = [os.path.join(out, str(li), str(ch), f"{item}.mp4") for li in range(1, langs + 1)]
            item += 1
            if all(os.path.isfile(p) for p in paths):  # уже скачано прошлым запуском — не тянем заново
                stats["skipped"] += langs
                continue
            try:
                vids = pick(search(query, key), langs, min_dur)
            except Exception as e:  # noqa: BLE001 — один запрос не должен валить всю главу
                log(f"  [!] Pexels не ответил на «{query}»: {e}")
                continue
            if not vids:
                log(f"  [!] Не нашлось видео: «{query}»")
                continue
            if sum(v.get("duration", 0) >= min_dur for v in vids) < langs:
                log(f"  [⚠] «{query}»: длинных (от {min_dur:g} с) не хватило, добрал короткими")
            log(f"  [⬇] «{query}»")
            for i, (v, p) in enumerate(zip(vids, paths)):
                if os.path.isfile(p):
                    continue
                bf = best_file(v, max_w)
                log(f"      язык {i + 1}: {v.get('duration')} с, {bf.get('width')}×{bf.get('height')} → {ch}/{os.path.basename(p)}")
                try:
                    download(bf["link"], p, stop)
                    stats["stocks"] += 1
                except Exception as e:  # noqa: BLE001
                    log(f"      [!] не скачалось: {e}")
            continue
        if "Файл" in line:
            name = clean(line, "Файл")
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
                log(f"  [!] Нет файла в материалах: «{name}»")
                stats["missing"] += 1
            item += 1
    return {**stats, "dir": out, "chapters": ch + 1}
