"""
Prepara os artefatos portáteis 100% autocontidos para o instalador Windows da Minha Financeira:
1. Gera icon.ico (multi-resolução 16..256) e icon.png (512x512) a partir do brasão oficial MF Private Obsidian.
2. Monta desktop/portable_runtime/python_runtime (Python 3.12 + CRT DLLs + requirements do backend).
3. Monta desktop/app_engine_clean (desktop_launcher.py + código limpo do backend + frontend/dist, zero dados pessoais).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

DESKTOP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DESKTOP_DIR.parent
PORTABLE_DIR = DESKTOP_DIR / "portable_runtime"
PY_RUNTIME_DIR = PORTABLE_DIR / "python_runtime"
ENGINE_CLEAN_DIR = DESKTOP_DIR / "app_engine_clean"


def generate_icons() -> None:
    logo_src = REPO_ROOT / "frontend" / "public" / "icon-512.png"
    if not logo_src.is_file():
        raise FileNotFoundError(f"Emblema oficial não encontrado em: {logo_src}")

    src_img = Image.open(logo_src).convert("RGBA")
    if src_img.size != (512, 512):
        src_img = src_img.resize((512, 512), Image.Resampling.LANCZOS)

    # Máscara arredondada supersampled 4x (rx proporcional ao emblema Private Obsidian) para transparência nítida no Windows
    ss = 2048
    mask_hi = Image.new("L", (ss, ss), 0)
    draw = ImageDraw.Draw(mask_hi)
    margin = int(ss * (16 / 512))
    radius = int(ss * (108 / 512))
    draw.rounded_rectangle((margin, margin, ss - margin - 1, ss - margin - 1), radius=radius, fill=255)
    mask_512 = mask_hi.resize((512, 512), Image.Resampling.LANCZOS)

    emblem = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    emblem.paste(src_img, (0, 0), mask=mask_512)

    png_path = DESKTOP_DIR / "icon.png"
    ico_path = DESKTOP_DIR / "icon.ico"
    emblem.save(png_path, format="PNG", optimize=True)
    emblem.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"[OK] Ícones oficiais Minha Financeira gerados: {ico_path} ({ico_path.stat().st_size} bytes)")


def _reset_dir(target: Path) -> None:
    if target.exists():
        for child in list(target.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    shutil.rmtree(child, ignore_errors=True)
    else:
        target.mkdir(parents=True, exist_ok=True)


def build_python_runtime() -> None:
    base_py = Path(sys.executable).resolve().parent
    print(f"[INFO] Construindo python_runtime limpo a partir de: {base_py}")
    _reset_dir(PY_RUNTIME_DIR)

    # Copia executáveis e DLLs da raiz do Python 3.12
    for item in base_py.iterdir():
        if item.is_file() and item.suffix.lower() in (".exe", ".dll", ".pyd", "._pth"):
            if item.name.lower().startswith("python") or "vcruntime" in item.name.lower():
                shutil.copy2(item, PY_RUNTIME_DIR / item.name)

    # Copia DLLs extras de CRT (Universal C Runtime / VC++ Redist) se disponíveis para rodar em qualquer Windows 10/11 limpo
    for ref_py in (
        Path(r"D:\.cache_build_adm_financeira\portable_runtime\python_runtime"),
        Path(r"D:\ROBO EDITOR\desktop\portable_runtime\python_runtime"),
    ):
        if ref_py.is_dir():
            for dll in ref_py.glob("*.dll"):
                if any(skip in dll.name.lower() for skip in ("tcl", "tk86", "_tkinter")):
                    continue
                dst_dll = PY_RUNTIME_DIR / dll.name
                if not dst_dll.exists():
                    shutil.copy2(dll, dst_dll)

    # Copia pasta DLLs (.pyd / .dll do stdlib, ignorando tcl/tk pesados)
    src_dlls = base_py / "DLLs"
    dst_dlls = PY_RUNTIME_DIR / "DLLs"
    dst_dlls.mkdir(parents=True, exist_ok=True)
    for item in src_dlls.iterdir():
        low = item.name.lower()
        if any(skip in low for skip in ("tcl", "tk86", "_tkinter")):
            continue
        if item.is_file():
            shutil.copy2(item, dst_dlls / item.name)

    # Copia stdlib (Lib/) sem site-packages, test, tkinter, idlelib, turtledemo, ensurepip
    skip_lib_dirs = {
        "site-packages",
        "test",
        "tests",
        "idlelib",
        "tkinter",
        "turtledemo",
        "ensurepip",
        "__pycache__",
    }
    shutil.copytree(
        base_py / "Lib",
        PY_RUNTIME_DIR / "Lib",
        ignore=lambda cur, names: [n for n in names if n in skip_lib_dirs or n.endswith(".pyc")],
    )
    site_packages = PY_RUNTIME_DIR / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    (PY_RUNTIME_DIR / "Scripts").mkdir(parents=True, exist_ok=True)

    # Instala exclusivamente os pacotes de backend/requirements.txt no site-packages portátil usando cache em D:
    req_file = REPO_ROOT / "backend" / "requirements.txt"
    pip_env = dict(os.environ)
    pip_cache = Path(r"D:\Caches_C\pip-cache")
    if pip_cache.is_dir():
        pip_env["PIP_CACHE_DIR"] = str(pip_cache)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--upgrade",
            "--no-warn-script-location",
            "--target",
            str(site_packages),
            "-r",
            str(req_file),
        ],
        env=pip_env,
        check=True,
    )

    # Limpa caches desnecessários para reduzir tamanho do instalador
    for pycache in PY_RUNTIME_DIR.rglob("__pycache__"):
        shutil.rmtree(pycache, ignore_errors=True)

    # Smoke test 100% isolado (PYTHONNOUSERSITE=1)
    portable_exe = PY_RUNTIME_DIR / "python.exe"
    env = dict(os.environ)
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONPATH"] = ""
    subprocess.run(
        [
            str(portable_exe),
            "-c",
            (
                "import fastapi, uvicorn, sqlalchemy, pydantic, multipart, "
                "bcrypt, cryptography, jose, dateutil, aiofiles, sqlite3; "
                "print('[OK] Smoke test python_runtime isolado aprovado!')"
            ),
        ],
        env=env,
        check=True,
    )


def stage_clean_engine() -> None:
    _reset_dir(ENGINE_CLEAN_DIR)

    # 1. Launcher Desktop
    shutil.copy2(REPO_ROOT / "desktop_launcher.py", ENGINE_CLEAN_DIR / "desktop_launcher.py")

    # 2. Backend (apenas código-fonte limpo — ZERO .db, ZERO .jwt_secret, ZERO RENDER_ENV_VARS_PRIVADO.txt)
    dst_backend = ENGINE_CLEAN_DIR / "backend"
    dst_backend.mkdir(parents=True, exist_ok=True)
    for py_file in (REPO_ROOT / "backend").glob("*.py"):
        if py_file.name.startswith("test_"):
            continue
        shutil.copy2(py_file, dst_backend / py_file.name)
    shutil.copy2(REPO_ROOT / "backend" / "requirements.txt", dst_backend / "requirements.txt")

    for sub in ("routers", "services"):
        dst_sub = dst_backend / sub
        dst_sub.mkdir(parents=True, exist_ok=True)
        for py_file in (REPO_ROOT / "backend" / sub).glob("*.py"):
            if py_file.name.startswith("test_"):
                continue
            shutil.copy2(py_file, dst_sub / py_file.name)

    # 3. Frontend compilado (frontend/dist)
    src_dist = REPO_ROOT / "frontend" / "dist"
    if not (src_dist / "index.html").is_file():
        raise RuntimeError(f"Build do frontend ausente em {src_dist}. Rode npm.cmd run build primeiro.")
    shutil.copytree(src_dist, ENGINE_CLEAN_DIR / "frontend" / "dist")

    print(f"[OK] Engine limpa preparada em: {ENGINE_CLEAN_DIR}")


if __name__ == "__main__":
    generate_icons()
    build_python_runtime()
    stage_clean_engine()
    print("[DONE] Artefatos portáteis da Minha Financeira prontos para electron-builder!")
