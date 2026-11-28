"""Автообновление через GitHub Releases: новая версия = релиз с тегом vX.Y.Z.

Скачиваем архив исходников тега, при смене requirements.txt доставляем библиотеки (до замены файлов —
если не встанут, остаёмся на старой версии), заменяем файлы программы и перезапускаемся.
Настройки, пресеты, .venv и tools/ не трогаем: их нет в списке файлов программы.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

REPO = "fggtf24-cyber/yaitseslop"
ROOT = os.path.dirname(os.path.abspath(__file__))
UA = {"User-Agent": "yaitseslop-updater", "Accept": "application/vnd.github+json"}
FILES = {"app.py", "core.py", "stocks.py", "update.py", "version.txt", "requirements.txt", "README.md", "icon.ico",
         "installer/install.ps1", "ui/index.html"}
NOWIN = 0x08000000


def version() -> str:
    try:
        with open(os.path.join(ROOT, "version.txt"), encoding="utf-8-sig") as f:
            return f.read().strip()
    except OSError:
        return "0.0.0"


def parse(v: str) -> tuple:
    return tuple(int("".join(c for c in p if c.isdigit()) or 0) for p in (v.strip().lstrip("vV").split(".") + ["0"] * 3)[:3])


def installed() -> bool:
    """Обновляемся только в установленной программе; из git-клона — через git pull."""
    return os.path.isfile(os.path.join(ROOT, ".venv", "Scripts", "python.exe")) and not os.path.isdir(os.path.join(ROOT, ".git"))


def check() -> dict | None:
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest", headers=UA)
    with urllib.request.urlopen(req, timeout=8) as r:
        rel = json.loads(r.read().decode("utf-8"))
    tag = rel.get("tag_name") or ""
    if not tag or parse(tag) <= parse(version()):
        return None
    return {"version": tag.lstrip("vV"), "notes": (rel.get("body") or "")[:1500],
            "zip": f"https://codeload.github.com/{REPO}/zip/refs/tags/{tag}"}


def install(info: dict) -> None:
    """Исключение = ничего не заменено."""
    with urllib.request.urlopen(urllib.request.Request(info["zip"], headers={"User-Agent": UA["User-Agent"]}), timeout=120) as r:
        z = zipfile.ZipFile(io.BytesIO(r.read()))
    names = [n for n in z.namelist() if not n.endswith("/")]
    prefix = next((n[:-len("app.py")] for n in names if n.endswith("/app.py") and n.count("/") == 1), None)
    if prefix is None:
        raise RuntimeError("в архиве обновления нет программы")
    files = {n[len(prefix):]: n for n in names if n.startswith(prefix) and n[len(prefix):] in FILES}

    new_req = z.read(files["requirements.txt"]) if "requirements.txt" in files else b""
    try:
        old_req = open(os.path.join(ROOT, "requirements.txt"), "rb").read()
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
            raise RuntimeError("не поставились библиотеки: " + r.stderr[-400:])

    for rel, name in files.items():
        dst = os.path.join(ROOT, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst + ".new", "wb") as f:
            f.write(z.read(name))
        os.replace(dst + ".new", dst)
    try:  # версия в «Приложениях» Windows
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Yaitseslop",
                            0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, info["version"])
    except OSError:
        pass


def restart() -> None:
    """Запустить заново через пару секунд (старое окно успеет закрыться)."""
    # не sys.executable: в uv-окружении это базовый питон из tools/python, без библиотек .venv
    exe = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
    subprocess.Popen(f'cmd /c ping -n 3 127.0.0.1 >nul & start "" "{exe}" "{os.path.join(ROOT, "app.py")}"',
                     creationflags=NOWIN, cwd=ROOT)
