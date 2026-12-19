"""Автообновление через GitHub Releases: новая версия = релиз с тегом vX.Y.Z.

Скачиваем архив исходников тега, при смене requirements.txt доставляем библиотеки (до замены файлов —
если не встанут, остаёмся на старой версии), заменяем файлы программы и перезапускаемся.
Настройки, пресеты, .venv и tools/ не трогаем: их нет в списке файлов программы.
"""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

REPO = "fggtf24-cyber/yaitseslop"
ROOT = os.path.dirname(os.path.abspath(__file__))
UA = {"User-Agent": "yaitseslop-updater", "Accept": "application/vnd.github+json"}
FILES = {"app.py", "core.py", "stocks.py", "update.py", "version.txt", "requirements.txt", "README.md", "icon.ico",
         "installer/install.ps1", "ui/index.html", "ui/logo.png"}
NOWIN = 0x08000000
BASE_VERSION = "1.4.0"
BASE_COMMIT = "7f0b57d71f2e168a7ab8b1d5f05f98673ea21bf7"
BASE_DIGEST = "d8315e349e95d4f31cf7bc9b30a1c8c73778d9d0db7a3f8f73211710e0b829ce"


def version(root=None) -> str:
    try:
        with open(os.path.join(root or ROOT, "version.txt"), encoding="utf-8-sig") as f:
            return f.read().strip()
    except OSError:
        return "0.0.0"


def parse(v: str) -> tuple:
    return tuple(int("".join(c for c in p if c.isdigit()) or 0) for p in (v.strip().lstrip("vV").split(".") + ["0"] * 3)[:3])


def installed() -> bool:
    """Обновляемся только в установленной программе; из git-клона — через git pull."""
    return os.path.isfile(os.path.join(ROOT, ".venv", "Scripts", "python.exe")) and not os.path.isdir(os.path.join(ROOT, ".git"))


def backup(root: str, target: str) -> None:
    """Снимок установленной версии до замены файлов. Один и тот же код у установщика и автообновления."""
    current = version(root)
    if current == target or current == "0.0.0" or not re.fullmatch(r"\d+\.\d+\.\d+", current):
        return
    if not all(os.path.isfile(os.path.join(root, p)) for p in FILES):
        return  # неполная старая установка — не затираем хорошую резервную копию
    folder = os.path.join(root, "rollback")
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".part", dir=folder)
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for rel in sorted(FILES):
                z.write(os.path.join(root, rel), rel)
        os.replace(tmp, os.path.join(folder, current + ".zip"))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _archives() -> dict[str, str]:
    folder = os.path.join(ROOT, "rollback")
    if not installed() or not os.path.isdir(folder):
        return {}
    found = {}
    for entry in os.scandir(folder):
        if not entry.is_file() or not re.fullmatch(r"(?:base-)?\d+\.\d+\.\d+\.zip", entry.name):
            continue
        try:
            with zipfile.ZipFile(entry.path) as z:
                if not FILES.issubset(z.namelist()):
                    continue
                v = z.read("version.txt").decode("utf-8-sig").strip()
                if entry.name.removeprefix("base-") != v + ".zip" or parse(v) >= parse(version()):
                    continue
                if v not in found or not entry.name.startswith("base-"):
                    found[v] = entry.path
        except (OSError, ValueError, zipfile.BadZipFile):
            continue
    return found


def rollback_versions() -> list[str]:
    return sorted(_archives(), key=parse, reverse=True)


def downloadable_rollback() -> str:
    # Обновлятор 1.4.0 заменял файлы без снимка. Сеть нужна только при явном выборе отката.
    return BASE_VERSION if installed() and parse(version()) > parse(BASE_VERSION) else ""


def rollback(target: str) -> None:
    from core import tr  # отдельному snapshot.py в установщике нужен только стандартный Python
    path = _archives().get(target)
    if path:
        with zipfile.ZipFile(path) as z:
            data = {rel: z.read(rel) for rel in FILES}
    elif target and target == downloadable_rollback():
        data = _github_files(f"https://codeload.github.com/{REPO}/zip/{BASE_COMMIT}")
        digest = hashlib.sha256(b"".join(hashlib.sha256(data[rel]).digest() for rel in sorted(FILES)))
        if digest.hexdigest() != BASE_DIGEST:
            raise ValueError(tr("Копия 1.4.0 не прошла проверку", "Version 1.4.0 failed verification",
                                "Копія 1.4.0 не пройшла перевірку"))
    else:
        raise ValueError(tr("Нет резервной копии этой версии", "No backup found for this version",
                            "Резервної копії цієї версії немає"))
    _replace(data, target)


def _replace(data: dict[str, bytes], target: str) -> None:
    """Сначала распаковать и проверить весь комплект. При ошибке замены вернуть исходные файлы."""
    from core import tr
    if set(data) != FILES or data["version.txt"].decode("utf-8-sig").strip() != target:
        raise ValueError(tr("Неполный комплект файлов или неверная версия", "Files are missing or the version is incorrect",
                            "Бракує файлів або вказано неправильну версію"))
    for name in FILES:
        if name.endswith(".py"):
            compile(data[name], name, "exec")
    backup(ROOT, target)
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".update-") as tmp:
        old, replaced = {}, []
        for rel, content in data.items():
            path = os.path.join(tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(content)
            dst = os.path.join(ROOT, rel)
            if os.path.isfile(dst):
                with open(dst, "rb") as f:
                    old[rel] = f.read()
        try:
            for rel in sorted(data, key=lambda p: (p == "version.txt", p)):
                dst = os.path.join(ROOT, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.replace(os.path.join(tmp, rel), dst)
                replaced.append(rel)
        except OSError:
            for rel in reversed(replaced):
                dst = os.path.join(ROOT, rel)
                if rel in old:
                    path = os.path.join(tmp, rel)
                    with open(path, "wb") as f:
                        f.write(old[rel])
                    os.replace(path, dst)
                else:
                    os.remove(dst)
            raise
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Yaitseslop",
                            0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            if os.path.normcase(winreg.QueryValueEx(k, "InstallLocation")[0]) == os.path.normcase(ROOT):
                winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, target)
    except (OSError, ImportError):
        pass


def check() -> dict | None:
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest", headers=UA)
    with urllib.request.urlopen(req, timeout=8) as r:
        rel = json.loads(r.read().decode("utf-8"))
    tag = rel.get("tag_name") or ""
    if not tag or parse(tag) <= parse(version()):
        return None
    return {"version": tag.lstrip("vV"), "notes": (rel.get("body") or "")[:1500],
            "zip": f"https://codeload.github.com/{REPO}/zip/refs/tags/{tag}"}


def _github_files(url: str) -> dict[str, bytes]:
    from core import tr
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]}), timeout=120) as r:
        z = zipfile.ZipFile(io.BytesIO(r.read()))
    names = [n for n in z.namelist() if not n.endswith("/")]
    prefix = next((n[:-len("app.py")] for n in names if n.endswith("/app.py") and n.count("/") == 1), None)
    if prefix is None:
        raise RuntimeError(tr("В архиве обновления нет программы", "The update archive does not contain the app",
                              "В архіві оновлення немає програми"))
    files = {n[len(prefix):]: n for n in names if n.startswith(prefix) and n[len(prefix):] in FILES}

    with z:
        data = {rel: z.read(name) for rel, name in files.items()}
    if set(data) != FILES:
        raise RuntimeError(tr("В архиве обновления не хватает файлов", "The update archive is missing files",
                              "В архіві оновлення бракує файлів"))
    return data


def install(info: dict) -> None:
    """Исключение = ничего не заменено."""
    from core import tr
    data = _github_files(info["zip"])
    new_req = data["requirements.txt"]
    try:
        with open(os.path.join(ROOT, "requirements.txt"), "rb") as f:
            old_req = f.read()
    except OSError:
        old_req = b""
    if new_req.strip() and new_req.strip() != old_req.strip():
        fd, path = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "wb") as f:
            f.write(new_req)
        env = {**os.environ, "UV_PYTHON_INSTALL_DIR": os.path.join(ROOT, "tools", "python"), "UV_HTTP_TIMEOUT": "300"}
        try:
            r = subprocess.run([os.path.join(ROOT, "tools", "uv", "uv.exe"), "pip", "install", "--python",
                                os.path.join(ROOT, ".venv", "Scripts", "python.exe"), "-r", path],
                               env=env, capture_output=True, text=True, errors="replace", creationflags=NOWIN)
        finally:
            os.remove(path)
        if r.returncode:
            raise RuntimeError(tr("Не удалось установить библиотеки", "Could not install dependencies",
                                  "Не вдалося встановити бібліотеки") + " — " + r.stderr[-400:])

    _replace(data, info["version"])


def restart() -> None:
    """Запустить заново через пару секунд (старое окно успеет закрыться)."""
    # не sys.executable: в uv-окружении это базовый питон из tools/python, без библиотек .venv
    exe = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
    subprocess.Popen(f'cmd /c ping -n 3 127.0.0.1 >nul & start "" "{exe}" "{os.path.join(ROOT, "app.py")}"',
                     creationflags=NOWIN, cwd=ROOT)


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--backup":
    backup(sys.argv[2], sys.argv[3])
