"""Озвучка текста через Lumean Public API (https://api.lumean.app/api/public)."""
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile

from core import LumeanCancelled, kind, nkey, probe, tr
import update

BASE = "https://api.lumean.app/api/public"
DONE_STATUSES = {"completed", "done", "finished", "partially_completed"}
FAIL_STATUSES = {"failed", "error", "cancelled", "canceled", "rejected"}


def _check_stop(stop) -> None:
    if stop is not None and stop.is_set():
        raise LumeanCancelled()


def _req(method: str, path_or_url: str, api_key: str, body: dict | None = None, timeout: int = 25) -> dict:
    url = path_or_url if path_or_url.startswith("http") else f"{BASE}{path_or_url}"
    if not url.startswith(BASE + "/"):
        raise ValueError("Неизвестный адрес Lumean API")
    headers = {
        "Accept": "application/json",
        "User-Agent": "yaitseslop-lumean",
    }
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=data, headers=headers, method=method)
    req.add_unredirected_header("X-API-KEY", api_key.strip())
    try:
        with urlopen(req, timeout=timeout, context=update._ssl_context()) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {}
    except HTTPError as e:
        detail = ""
        try:
            err_body = json.loads(e.read().decode("utf-8", "replace"))
            detail = err_body.get("message") or ""
            if not detail and isinstance(err_body.get("errors"), dict):
                detail = "; ".join(str(v[0] if isinstance(v, list) else v) for v in err_body["errors"].values())
        except Exception:
            pass
        raise RuntimeError(f"Lumean API HTTP {e.code}" + (f": {detail}" if detail else "")) from e
    except URLError as e:
        raise RuntimeError(tr("Не удалось подключиться к Lumean API", "Could not connect to Lumean API",
                              "Не вдалося підключитися до Lumean API") + f": {e.reason}") from e


def _download_bytes(url: str, timeout: int = 120) -> bytes:
    if urlparse(url).scheme != "https":
        raise ValueError("Ожидалась HTTPS-ссылка на файл озвучки")
    req = Request(url, headers={"User-Agent": "yaitseslop-lumean"})
    with urlopen(req, timeout=timeout, context=update._ssl_context()) as r:
        return r.read()


def _browse_templates(key: str) -> list[dict]:
    """Рекурсивно обходит папки и шаблоны через GET /templates/browse."""
    out, seen_tpl, seen_dir = [], set(), set()
    queue = [(None, "")]
    while queue and len(seen_dir) < 100:
        folder_id, folder_path = queue.pop(0)
        if folder_id in seen_dir:
            continue
        seen_dir.add(folder_id)
        for page in range(1, 21):
            q = f"/templates/browse?per_page=30&page={page}&task_type=tts"
            if folder_id:
                q += f"&folder_id={folder_id}"
            res = _req("GET", q, key)
            data = res.get("data")
            items = (data.get("items") or data.get("data") or []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            for it in items:
                if not isinstance(it, dict):
                    continue
                kind = str(it.get("type") or "").lower()
                iid = str(it.get("id") or "")
                name = str(it.get("name") or iid)
                if kind == "folder" and iid and iid not in seen_dir:
                    sub = f"{folder_path}/{name}" if folder_path else name
                    queue.append((iid, sub))
                elif kind in ("template", "") and iid and iid not in seen_tpl:
                    seen_tpl.add(iid)
                    out.append({
                        "id": iid,
                        "name": name,
                        "service": str(it.get("service_key") or it.get("service") or ""),
                        "folder": folder_path,
                    })
            meta = (data.get("meta") or data) if isinstance(data, dict) else (res.get("meta") or {})
            cur = int((meta or {}).get("current_page") or page)
            last = int((meta or {}).get("last_page") or page)
            if cur >= last or not items:
                break
    return out


def templates(api_key: str) -> list[dict]:
    """Список шаблонов (Templates, включая папки вроде channels) из аккаунта Lumean."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError(tr("Укажи API-ключ Lumean", "Enter your Lumean API key", "Вкажи API-ключ Lumean"))
    out, seen = [], set()
    try:
        for t in _browse_templates(key):
            if t["id"] not in seen:
                seen.add(t["id"])
                out.append(t)
    except Exception:
        pass
    next_url = "/templates?per_page=30"
    for _ in range(20):
        if not next_url:
            break
        res = _req("GET", next_url, key)
        data = res.get("data")
        if isinstance(data, dict):
            rows = data.get("data") or data.get("items") or []
            next_url = data.get("next_page_url") or ""
            meta = data.get("meta") or res.get("meta") or {}
        elif isinstance(data, list):
            rows = data
            next_url = (res.get("links") or {}).get("next") or ""
            meta = res.get("meta") or {}
        else:
            rows, next_url, meta = [], "", {}
        if not next_url and isinstance(meta, dict):
            cur, last = int(meta.get("current_page") or 0), int(meta.get("last_page") or 0)
            if cur and cur < last:
                next_url = f"/templates?per_page=30&page={cur + 1}"
        for t in rows:
            tid = str(t.get("id") or "")
            if not tid or tid in seen:
                continue
            seen.add(tid)
            folder = ""
            if isinstance(t.get("folder"), dict):
                folder = str(t["folder"].get("name") or "")
            elif t.get("folder_name"):
                folder = str(t.get("folder_name") or "")
            out.append({
                "id": tid,
                "name": str(t.get("name") or tid),
                "service": str(t.get("service_key") or ""),
                "folder": folder,
            })
    out.sort(key=lambda x: (0 if x.get("folder") else 1, (x.get("folder") or "").lower(), x["name"].lower()))
    return out


def _read_text(path: str) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            with open(path, encoding=enc) as f:
                return f.read().strip()
        except UnicodeDecodeError:
            continue
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().strip()


def _safe_name(name: str, fallback: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip()).strip(". ")
    return clean or fallback


def _resolve_file_url(api_key: str, item) -> tuple[str, str]:
    raw = item.get("path") or item.get("url") or "" if isinstance(item, dict) else str(item or "")
    if not raw:
        raise RuntimeError(tr("Lumean вернул пустой путь к файлу", "Lumean returned an empty file path",
                              "Lumean повернув порожній шлях до файлу"))
    if raw.startswith(("http://", "https://")):
        name = os.path.basename(urlparse(raw).path) or "audio.mp3"
        return raw, name
    res = _req("POST", "/storage/url", api_key, {"path": raw, "download": True})
    url = ((res.get("data") or {}) if isinstance(res.get("data"), dict) else {}).get("url") or res.get("url") or ""
    if not url:
        raise RuntimeError(tr("Не удалось получить ссылку на скачивание из Lumean",
                              "Could not get a download URL from Lumean",
                              "Не вдалося отримати посилання для завантаження з Lumean"))
    name = os.path.basename(raw.split("?")[0]) or "audio.mp3"
    return url, name


def _to_float(val) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def wallet_info(api_key: str) -> dict:
    """Баланс в евро/LMC и остаток токенов подписки."""
    key = (api_key or "").strip()
    out = {"balance_lmc": None, "balance_eur": None, "eur_per_lmc": None, "tokens_remaining": None}
    if not key:
        return out
    try:
        res = _req("GET", "/wallets", key, timeout=12)
        raw = res.get("data")
        if isinstance(raw, dict):
            wallets = raw.get("items") or raw.get("wallets") or raw.get("data") or ([raw] if "balance" in raw else [])
        elif isinstance(raw, list):
            wallets = raw
        else:
            wallets = []
        w = next((x for x in wallets if isinstance(x, dict) and x.get("purpose") == "main"),
                 next((x for x in wallets if isinstance(x, dict) and str((x.get("asset") or {}).get("code") or x.get("currency") or "").upper() in ("LUMC", "LMC")),
                      wallets[0] if wallets else None))
        if isinstance(w, dict):
            num = _to_float(w.get("balance_formatted"))
            if num is None:
                bal = w.get("balance") if w.get("balance") is not None else w.get("available_balance")
                num = _to_float(bal)
                if num is not None:
                    asset = w.get("asset") if isinstance(w.get("asset"), dict) else {}
                    prec = int(w.get("precision") or asset.get("precision") or 0)
                    if prec > 0 and isinstance(bal, int):
                        num /= 10 ** prec
            if num is not None:
                out["balance_lmc"] = round(num, 6)
            conv = w.get("balance_converted")
            if isinstance(conv, dict) and str(conv.get("currency") or "").upper() == "EUR":
                eur = _to_float(conv.get("amount"))
                if eur is not None:
                    out["balance_eur"] = round(eur, 2)
                    if num and num > 0 and eur > 0:
                        out["eur_per_lmc"] = eur / num
    except Exception:
        pass
    try:
        res = _req("GET", "/subscriptions", key, timeout=12)
        raw = res.get("data")
        subs = raw.get("items") or raw.get("data") or [] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        rem = [int(s["tokens_remaining"]) for s in subs if isinstance(s, dict) and s.get("tokens_remaining") is not None]
        if rem:
            out["tokens_remaining"] = sum(rem)
    except Exception:
        pass
    return out


def estimate_batch(api_key: str, items: list[dict]) -> dict:
    """Бесплатная оценка стоимости озвучки в евро/LMC через POST /orders/chunks/preview и баланс кошелька."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError(tr("Укажи API-ключ Lumean", "Enter your Lumean API key", "Вкажи API-ключ Lumean"))
    w = wallet_info(key)
    eur_per_lmc = w["eur_per_lmc"]
    total_tokens = 0
    total_lmc = 0.0
    total_eur = 0.0
    has_lmc = False
    has_eur = False
    per_slot = {}
    for item in items:
        slot = int(item.get("slot", 0))
        text_path = item.get("text_path") or ""
        template_id = item.get("template_id") or ""
        if not text_path or not template_id or not os.path.isfile(text_path):
            continue
        text = _read_text(text_path)
        if not text:
            continue
        res = _req("POST", "/orders/chunks/preview", key, {
            "template_id": template_id,
            "input_text": text,
            "config_override": {"generation_mode": "paragraph" if item.get("paragraph_mode", True) else "default"},
        }, timeout=20)
        data = res.get("data") if isinstance(res.get("data"), dict) else res
        summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
        tokens = int(_to_float(summary.get("total_price_units")) or 0)
        cost = _to_float(summary.get("cost_lmc"))
        amounts = ((summary.get("cost_display") or {}).get("amounts") or {}) if isinstance(summary.get("cost_display"), dict) else {}
        api_eur = _to_float((amounts.get("eur") or {}).get("amount_formatted")) if isinstance(amounts.get("eur"), dict) else None
        slot_eur = (cost * eur_per_lmc) if (cost is not None and eur_per_lmc) else api_eur
        if (slot_eur is None or slot_eur == 0) and api_eur:
            slot_eur = api_eur
        total_tokens += tokens
        if cost is not None:
            total_lmc += cost
            has_lmc = True
        if slot_eur is not None:
            total_eur += slot_eur
            has_eur = True
        per_slot[str(slot)] = {
            "tokens": tokens,
            "cost_lmc": round(cost, 4) if cost is not None else None,
            "cost_eur": round(slot_eur, 4) if slot_eur is not None else None,
        }
    return {
        "total_tokens": total_tokens,
        "total_lmc": round(total_lmc, 4) if has_lmc else None,
        "total_eur": round(total_eur, 4) if has_eur else None,
        "balance_lmc": w["balance_lmc"],
        "balance_eur": w["balance_eur"],
        "tokens_remaining": w["tokens_remaining"],
        "per_slot": per_slot,
    }


def _unpack_archive(zip_path: str, dest_dir: str) -> str:
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            rel = info.filename.replace("\\", "/").lstrip("/")
            if not rel or rel.startswith("__MACOSX/") or ".." in rel.split("/"):
                continue
            name = os.path.basename(rel)
            if not name or ":" in name or kind(name) != "audio":
                continue
            target = os.path.join(dest_dir, name)
            with z.open(info) as src_f, open(target, "wb") as dst_f:
                dst_f.write(src_f.read())
    if not any(kind(f) == "audio" for f in os.listdir(dest_dir)):
        raise ValueError("В архиве нет аудиофайлов")
    return dest_dir


def _item_status_label(st: str, reason: str = "") -> str:
    s = (st or "").lower()
    if s in ("completed", "done", "finished"):
        return "[✓] готово"
    if s in ("processing", "running", "generating", "in_progress"):
        return "[…] в работе"
    if s in ("failed", "error", "cancelled", "canceled"):
        return f"[!] ошибка" + (f": {reason}" if reason else "")
    if s in ("queued", "pending", "created", "waiting"):
        return "[·] в очереди"
    return f"[{s or '?'}]"


def _log_order_items(o: dict, data: dict, log) -> None:
    items = [it for it in (data.get("items") or []) if isinstance(it, dict)]
    if not items:
        return
    items.sort(key=lambda it: (it.get("paragraph_index") if it.get("paragraph_index") is not None else 999999,
                               it.get("chunk_index") if it.get("chunk_index") is not None else 999999))
    total = len(items)
    seen = o.setdefault("item_states", {})
    for idx, it in enumerate(items, 1):
        iid = str(it.get("id") or idx)
        st = str(it.get("status") or "").lower()
        reason = str(it.get("failure_reason") or "")
        sig = (st, reason)
        if seen.get(iid) == sig:
            continue
        seen[iid] = sig
        p_idx = it.get("paragraph_index")
        c_idx = it.get("chunk_index")
        if p_idx is not None:
            part = f"абзац {int(p_idx) + 1}"
        elif c_idx is not None:
            part = f"абзац {int(c_idx) + 1}"
        else:
            part = f"абзац {idx}"
        log(f"  {o['label']} · {part}/{total} — {_item_status_label(st, reason)}")


def _concat_audio(blobs: list[tuple[str, bytes]], out_path: str) -> None:
    """Склеивает несколько чанков одного абзаца в один аудиофайл через ffmpeg."""
    if len(blobs) == 1:
        with open(out_path, "wb") as f:
            f.write(blobs[0][1])
        return
    with tempfile.TemporaryDirectory() as td:
        lst = os.path.join(td, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for idx, (ext, blob) in enumerate(blobs):
                part = os.path.join(td, f"p{idx}{ext}")
                with open(part, "wb") as pf:
                    pf.write(blob)
                safe = part.replace("'", "'\\''")
                f.write(f"file '{safe}'\n")
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", out_path],
            capture_output=True, text=True, errors="replace"
        )
        if r.returncode != 0 or not os.path.isfile(out_path):
            ext = blobs[0][0]
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, out_path],
                check=True, capture_output=True, text=True, errors="replace"
            )


def _collect_paragraph_groups(data: dict) -> list[list[str]]:
    """Группирует файлы чанков по абзацам: 1 абзац = 1 группа файлов."""
    paras = data.get("paragraphs")
    if isinstance(paras, list) and paras:
        direct = []
        for p in paras:
            if isinstance(p, dict):
                rf = p.get("result_file") or p.get("file") or p.get("path") or p.get("url")
                if rf:
                    direct.append([rf])
        if len(direct) == len(paras):
            return direct

    items = [it for it in (data.get("items") or []) if isinstance(it, dict) and it.get("result_file")]
    if not items:
        return []
    items.sort(key=lambda it: (
        it.get("paragraph_index") if it.get("paragraph_index") is not None else 999999,
        it.get("chunk_index") if it.get("chunk_index") is not None else 999999,
    ))
    groups = []
    cur_key = object()
    for idx, it in enumerate(items):
        p_idx = it.get("paragraph_index")
        key = ("p", int(p_idx)) if p_idx is not None else ("c", idx)
        if key != cur_key:
            cur_key = key
            groups.append([])
        groups[-1].append(it["result_file"])
    return groups


def _save_order_archive(key: str, label: str, order_data: dict, stem: str, out_dir: str, log, stop=None) -> tuple[str, int]:
    """Скачивает поабзацные файлы заказа, склеивает многочанковые абзацы и пакует в <stem>.zip."""
    groups = _collect_paragraph_groups(order_data)
    files_fallback = ((order_data.get("result") or {}).get("files") or [])
    if not groups and not files_fallback:
        raise RuntimeError("нет файлов в ответе")

    zip_path = os.path.join(out_dir, f"{stem}.zip")
    fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".part.zip")
    os.close(fd)
    count = 0
    try:
        if groups:
            log(f"▶ Скачиваю абзацы: {label} ({len(groups)} абз.)…")
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z, tempfile.TemporaryDirectory(dir=out_dir) as td:
                for pi, grp in enumerate(groups, 1):
                    _check_stop(stop)
                    blobs = []
                    for rf in grp:
                        _check_stop(stop)
                        url, fname = _resolve_file_url(key, rf)
                        ext = os.path.splitext(fname)[1] or ".mp3"
                        blobs.append((ext, _download_bytes(url)))
                    ext0 = blobs[0][0]
                    arc_name = f"{pi:03d}{ext0}"
                    if len(blobs) == 1:
                        z.writestr(arc_name, blobs[0][1])
                    else:
                        merged = os.path.join(td, arc_name)
                        _concat_audio(blobs, merged)
                        z.write(merged, arc_name)
                    count += 1
        elif len(files_fallback) == 1:
            url, fname = _resolve_file_url(key, files_fallback[0])
            blob = _download_bytes(url)
            if fname.lower().endswith(".zip") or zipfile.is_zipfile(__import__("io").BytesIO(blob)):
                with open(tmp, "wb") as f:
                    f.write(blob)
            else:
                if fname.lower().startswith("result."):
                    fname = f"001{os.path.splitext(fname)[1] or '.mp3'}"
                with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                    z.writestr(fname, blob)
            count = 1
        else:
            log(f"▶ Скачиваю файлы: {label} ({len(files_fallback)} шт.)…")
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                seen_arc = set()
                for fi, item in enumerate(files_fallback, 1):
                    _check_stop(stop)
                    url, fname = _resolve_file_url(key, item)
                    ext = os.path.splitext(fname)[1] or ".mp3"
                    if fname.lower().startswith("result.") or fname in seen_arc:
                        fname = f"{fi:03d}{ext}"
                    seen_arc.add(fname)
                    z.writestr(fname, _download_bytes(url))
                    count += 1
        os.replace(tmp, zip_path)
        return zip_path, count
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def download_recent(api_key: str, items: list[dict], out_dir: str, log=print, stop=None) -> dict:
    """Скачивает архивы последних готовых заказов с Lumean без создания новой генерации."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError(tr("Укажи API-ключ Lumean", "Enter your Lumean API key", "Вкажи API-ключ Lumean"))
    os.makedirs(out_dir, exist_ok=True)
    res = _req("GET", "/orders?per_page=15", key, timeout=20)
    raw = res.get("data")
    rows = (raw.get("items") or raw.get("data") or []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    done_rows = [r for r in rows if isinstance(r, dict) and str(r.get("status") or "").lower() in DONE_STATUSES]
    if not done_rows:
        raise RuntimeError(tr("В Lumean нет готовых заказов для скачивания",
                              "No completed Lumean orders found to download",
                              "У Lumean немає готових замовлень для завантаження"))

    limit = max(1, len(items)) if items else min(3, len(done_rows))
    picked = []
    used_ids = set()
    for it in items:
        tid = it.get("template_id") or ""
        match = next((r for r in done_rows if r.get("id") not in used_ids and (not tid or str(r.get("template_id") or "") == tid)), None)
        if match:
            used_ids.add(match["id"])
            picked.append((it, match))
    if items and not picked:
        raise ValueError("Нет готовых заказов для выбранных шаблонов.")
    if not picked:
        for idx, r in enumerate(done_rows[:limit]):
            picked.append(({"slot": idx, "label": r.get("name") or f"#{idx + 1}", "text_path": ""}, r))

    archives, voice_folders, failed = [], {}, []
    used_names = set()
    for idx, (it, row) in enumerate(picked, 1):
        _check_stop(stop)
        oid = str(row.get("id") or "")
        label = it.get("label") or row.get("name") or f"#{idx}"
        det = _req("GET", f"/orders/{oid}", key, timeout=20).get("data") or row
        text_path = it.get("text_path") or ""
        base_stem = os.path.splitext(os.path.basename(text_path))[0] if text_path else (row.get("name") or f"lumean_{idx}")
        stem = _safe_name(base_stem, f"lumean_{idx}")[:60].strip(" ._-") or f"lumean_{idx}"
        if stem.lower() in used_names:
            stem = f"{idx}_{stem}"
        original = stem
        number = 1
        while stem.lower() in used_names or any(os.path.exists(os.path.join(out_dir, stem + ext)) for ext in ("", ".zip")):
            number += 1
            stem = f"{original}_{number}"
        used_names.add(stem.lower())
        try:
            zip_path, count = _save_order_archive(key, label, det, stem, out_dir, log, stop)
            archives.append(zip_path)
            voice_dir = _unpack_archive(zip_path, os.path.join(out_dir, stem))
            if "slot" in it:
                voice_folders[str(it["slot"])] = voice_dir
            log(f"  ✓ {label} → {os.path.basename(zip_path)} ({count} абз. в {stem}/)")
        except LumeanCancelled:
            raise
        except Exception as e:
            failed.append(f"{label}: {e}")
            log(f"  [!] {label} · {e}")

    return {"dir": out_dir, "archives": archives, "voice_folders": voice_folders, "failed": failed}


def _split_dp(durs: list[float], targets: list[float]) -> list[tuple[int, int]]:
    n, k = len(durs), len(targets)
    pref = [0.0]
    for d in durs:
        pref.append(pref[-1] + d)
    inf = 1e18
    dp = [[inf] * (n + 1) for _ in range(k + 1)]
    prv = [[-1] * (n + 1) for _ in range(k + 1)]
    dp[0][0] = 0.0
    for g in range(1, k + 1):
        for i in range(g, n - (k - g) + 1):
            for j in range(g - 1, i):
                seg = pref[i] - pref[j]
                cost = dp[g - 1][j] + (seg - targets[g - 1]) ** 2
                if cost < dp[g][i]:
                    dp[g][i] = cost
                    prv[g][i] = j
    bounds = []
    cur = n
    for g in range(k, 0, -1):
        j = prv[g][cur]
        bounds.append((j, cur))
        cur = j
    bounds.reverse()
    return bounds


def _detect_silences(audio_path: str) -> list[float]:
    """Ищет середины тихих пауз через ffmpeg silencedetect."""
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", audio_path, "-af", "silencedetect=noise=-35dB:d=0.18", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace"
    )
    starts, mids = [], []
    for line in r.stderr.splitlines():
        m1 = re.search(r"silence_start:\s*([0-9.]+)", line)
        if m1:
            starts.append(float(m1.group(1)))
            continue
        m2 = re.search(r"silence_end:\s*([0-9.]+)", line)
        if m2 and starts:
            s = starts.pop(0)
            mids.append((s + float(m2.group(1))) / 2.0)
    return mids


def split_voice_by_text(text_path: str, voice_dir: str, output_dir: str, label: str = "", log=print, stop=None) -> int:
    """Пересоздаёт файлы озвучки 001.mp3..00K.mp3 в voice_dir напрямую по абзацам текста через ffmpeg."""
    _check_stop(stop)
    if not os.path.isfile(text_path):
        raise ValueError(tr("Не найден файл текста", "Script file not found", "Не знайдено файл тексту") + f": {text_path}")
    if not os.path.isdir(voice_dir):
        raise ValueError(tr("Не найдена папка озвучки", "Voice-over folder not found", "Не знайдено папку озвучення") + f": {voice_dir}")

    txt = _read_text(text_path)
    paras = [x.strip() for x in re.split(r"\n\s*\n", txt) if x.strip()]
    if not paras:
        raise ValueError(tr("В тексте нет абзацев", "No paragraphs found in script", "У тексті немає абзаців"))

    tag = label or os.path.basename(voice_dir)
    source = os.path.join(voice_dir, "_chunks")
    if not os.path.isdir(source) or not any(kind(f) == "audio" for f in os.listdir(source)):
        source = voice_dir
    audio = sorted((e.path for e in os.scandir(source) if e.is_file() and kind(e.name) == "audio"),
                   key=lambda p: nkey(os.path.basename(p)))
    chunk_files = [p for p in audio if os.path.splitext(os.path.basename(p))[0].isdigit()] or audio
    voice_dir = output_dir

    if not chunk_files:
        raise RuntimeError(tr("В папке озвучки нет аудиофайлов", "No audio files in voice-over folder",
                              "У папці озвучення немає аудіофайлів") + f": {voice_dir}")

    k = len(paras)
    tot_chr = sum(len(p) for p in paras)

    if len(chunk_files) >= k and k > 1:
        # Группируем чанки по абзацам (оптимальное DP-разбиение) и склеиваем через ffmpeg -c copy.
        durs = [probe(p)["duration"] for p in chunk_files]
        tot_dur = sum(durs)
        targets = [tot_dur * len(p) / tot_chr for p in paras]
        bounds = _split_dp(durs, targets)
        log(f"▶ {tag} · склеиваю {len(chunk_files)} чанков в {k} абзацев (ffmpeg)…")
        for idx, (a, b) in enumerate(bounds, 1):
            _check_stop(stop)
            out_mp3 = os.path.join(voice_dir, f"{idx:03d}.mp3")
            grp = chunk_files[a:b]
            if len(grp) == 1:
                shutil.copy2(grp[0], os.path.splitext(out_mp3)[0] + os.path.splitext(grp[0])[1])
            else:
                _concat_audio([(os.path.splitext(p)[1] or ".mp3", Path(p).read_bytes()) for p in grp], out_mp3)
        log(f"  ✓ {tag} → {k} файлов по абзацам")
        return k

    # Чанков меньше чем абзацев (или 1 общий файл): склеиваем в единый поток и режем по границам абзацев + паузам.
    log(f"▶ {tag} · разрезаю аудио на {k} абзацев по тексту (ffmpeg)…")
    with tempfile.TemporaryDirectory(dir=voice_dir) as td:
        if len(chunk_files) == 1:
            master = chunk_files[0]
        else:
            master = os.path.join(td, "master.mp3")
            _concat_audio([(os.path.splitext(p)[1] or ".mp3", Path(p).read_bytes()) for p in chunk_files], master)
        tot_dur = probe(master)["duration"]
        silences = _detect_silences(master) if k > 1 else []
        cuts = [0.0]
        acc = 0.0
        for p in paras[:-1]:
            acc += tot_dur * len(p) / tot_chr
            best = min((s for s in silences if cuts[-1] + 0.5 < s < tot_dur - 0.5 and abs(s - acc) <= 3.0),
                       key=lambda s: abs(s - acc), default=acc)
            cuts.append(max(cuts[-1] + 0.3, min(tot_dur - 0.3, best)))
        cuts.append(tot_dur)

        for idx in range(k):
            _check_stop(stop)
            start_t, end_t = cuts[idx], cuts[idx + 1]
            out_mp3 = os.path.join(voice_dir, f"{idx + 1:03d}.mp3")
            cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{start_t:.3f}", "-to", f"{end_t:.3f}",
                   "-i", master, "-vn", "-c:a", "libmp3lame", "-q:a", "2", out_mp3]
            subprocess.run(cmd, check=True)
    log(f"  ✓ {tag} → {k} файлов по абзацам")
    return k


def resplit_batch(items: list[dict], log=print, stop=None) -> dict:
    """Пересоздаёт файлы озвучки по абзацам текста для списка языков."""
    done, failed = [], []
    for it in items:
        _check_stop(stop)
        label = it.get("label") or str(it.get("slot", 0) + 1)
        text_path = it.get("text_path") or ""
        voice_dir = it.get("voice_dir") or ""
        try:
            # Публикуем только готовую нарезку. Оригиналы остаются на месте даже при отмене.
            original = voice_dir
            marker = os.path.join(voice_dir, "_source.json")
            if os.path.isfile(marker):
                with open(marker, encoding="utf-8") as f:
                    previous = json.load(f)
                if isinstance(previous, str) and os.path.dirname(previous) == os.path.dirname(voice_dir) and os.path.isdir(previous):
                    original = previous
            parent = os.path.dirname(original)
            with tempfile.TemporaryDirectory(dir=parent, prefix="_lumean_") as work:
                output = os.path.join(work, "result")
                os.mkdir(output)
                count = split_voice_by_text(text_path, original, output, label, log, stop)
                _check_stop(stop)
                with open(os.path.join(output, "_source.json"), "w", encoding="utf-8") as f:
                    json.dump(original, f)
                dest = original + "_paragraphs"
                suffix = 1
                while os.path.exists(dest):
                    suffix += 1
                    dest = f"{original}_paragraphs_{suffix}"
                os.rename(output, dest)
            done.append({"label": label, "count": count, "voice_dir": dest, "original": voice_dir, "slot": it["slot"]})
        except LumeanCancelled:
            raise
        except Exception as e:
            failed.append(f"{label}: {e}")
            log(f"  [!] {label} · {e}")
    return {"done": done, "failed": failed}


def generate_batch(api_key: str, items: list[dict], out_dir: str, log=print, stop=None) -> dict:
    """Создаёт заказы озвучки по абзацам в Lumean, логирует статусы и сохраняет архивы в out_dir."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError(tr("Укажи API-ключ Lumean", "Enter your Lumean API key", "Вкажи API-ключ Lumean"))
    if not items:
        raise ValueError(tr("Добавь хотя бы один текст и пресет голоса",
                            "Attach at least one script file and voice preset",
                            "Додай хоча б один файл тексту й пресет голосу"))
    os.makedirs(out_dir, exist_ok=True)

    orders = []
    for item in items:
        _check_stop(stop)
        label = item.get("label") or str(item.get("slot", 0) + 1)
        text_path = item.get("text_path") or ""
        template_id = item.get("template_id") or ""
        if not os.path.isfile(text_path):
            raise ValueError(tr("Не найден файл текста для «{0}»", "Script file not found for “{0}”",
                                "Не знайдено файл тексту для «{0}»").format(label))
        text = _read_text(text_path)
        if not text:
            raise ValueError(tr("Файл текста для «{0}» пустой", "Script file for “{0}” is empty",
                                "Файл тексту для «{0}» порожній").format(label))
        log(f"▶ Lumean · {label} · {os.path.basename(text_path)}…")
        res = _req("POST", "/orders", key, {
            "template_id": template_id,
            "input_text": text,
            "config_override": {"generation_mode": "paragraph" if item.get("paragraph_mode", True) else "default"},
        })
        order = res.get("data") if isinstance(res.get("data"), dict) else res
        oid = str(order.get("id") or "")
        if not oid:
            raise RuntimeError(tr("Lumean не вернул ID заказа для «{0}»",
                                  "Lumean did not return an order ID for “{0}”",
                                  "Lumean не повернув ID замовлення для «{0}»").format(label))
        o = {"id": oid, "slot": int(item.get("slot", 0)), "label": label, "text_path": text_path,
             "status": str(order.get("status") or "created").lower(), "order": order, "item_states": {}}
        _log_order_items(o, order, log)
        orders.append(o)

    deadline = time.monotonic() + 1800
    pending = [o for o in orders if o["status"] not in DONE_STATUSES | FAIL_STATUSES]
    while pending:
        if time.monotonic() > deadline:
            raise RuntimeError(tr("Превышено время ожидания озвучки Lumean",
                                  "Timed out waiting for Lumean voiceover",
                                  "Перевищено час очікування озвучення Lumean"))
        for _ in range(5):
            _check_stop(stop)
            time.sleep(0.5)
        still = []
        for o in pending:
            _check_stop(stop)
            res = _req("GET", f"/orders/{o['id']}", key)
            data = res.get("data") if isinstance(res.get("data"), dict) else res
            st = str(data.get("status") or o["status"]).lower()
            o["order"] = data
            _log_order_items(o, data, log)
            if st != o["status"]:
                o["status"] = st
                log(f"▶ {o['label']} · заказ: {st}")
            if st not in DONE_STATUSES | FAIL_STATUSES:
                still.append(o)
        pending = still

    archives, voice_folders, failed = [], {}, []
    used_names = set()
    for idx, o in enumerate(orders, 1):
        _check_stop(stop)
        if o["status"] in FAIL_STATUSES:
            msg = (o["order"].get("error") or o["order"].get("message") or o["status"])
            failed.append(f"{o['label']}: {msg}")
            log(f"  [!] {o['label']} · {msg}")
            continue
        stem = _safe_name(os.path.splitext(os.path.basename(o["text_path"]))[0], f"{idx}_{_safe_name(o['label'], 'voice')}")
        if stem.lower() in used_names:
            stem = f"{idx}_{stem}"
        original = stem
        number = 1
        while stem.lower() in used_names or any(os.path.exists(os.path.join(out_dir, stem + ext)) for ext in ("", ".zip")):
            number += 1
            stem = f"{original}_{number}"
        used_names.add(stem.lower())
        try:
            zip_path, count = _save_order_archive(key, o["label"], o["order"], stem, out_dir, log, stop)
            archives.append(zip_path)
            voice_dir = _unpack_archive(zip_path, os.path.join(out_dir, stem))
            voice_folders[str(o["slot"])] = voice_dir
            log(f"  ✓ {o['label']} → {os.path.basename(zip_path)} ({count} абз. в {stem}/)")
        except LumeanCancelled:
            raise
        except Exception as e:
            failed.append(f"{o['label']}: {e}")
            log(f"  [!] {o['label']} · {e}")

    return {"dir": out_dir, "archives": archives, "voice_folders": voice_folders, "failed": failed}
