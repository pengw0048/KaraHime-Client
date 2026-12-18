"""Exercise lazy client imports from an isolated bundle."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

from scripts.package_mac import source_files


def test_standalone_bundle(tmp_path):
    root = Path(__file__).resolve().parents[1]
    for source in source_files(root, windows=sys.platform == "win32"):
        relative = source.relative_to(root)
        assert relative.parts[0] in {"scripts", "web", "karoki", "native", "LICENSE", "pyproject.toml", "uv.lock"}
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    code = """
import ast
import importlib
import sys
from pathlib import Path

from karoki.preparation_process import FUNCTIONS
from karoki.player import HUD_SCRIPT
assert HUD_SCRIPT.is_file()
for name, module in FUNCTIONS.items():
    assert callable(getattr(importlib.import_module(module), name))
for path in Path("karoki").glob("*.py"):
    if path.stem != "windows_desktop" or sys.platform == "win32":
        module = importlib.import_module("karoki." + path.stem)
        assert Path(module.__file__).resolve() == path.resolve()
    for node in ast.walk(ast.parse(path.read_bytes())):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        if node.module == "karoki":
            for alias in node.names:
                assert path.with_name(alias.name + ".py").is_file(), (path, alias.name)
        elif node.module.startswith(("karoki.", "scripts.")):
            if node.module == "karoki.windows_runtime" and sys.platform != "win32":
                continue
            target = importlib.import_module(node.module)
            for alias in node.names:
                assert hasattr(target, alias.name), (path, node.module, alias.name)
"""
    subprocess.run([sys.executable, "-B", "-c", code], cwd=tmp_path, check=True,
                   env={**os.environ, "PYTHONPATH": str(tmp_path)}, timeout=40)


def test_client_has_no_model_downloads():
    root = Path(__file__).resolve().parents[1]
    for windows in (True, False):
        for path in source_files(root, windows=windows):
            if path.suffix in {".py", ".sh", ".toml", ".js"}:
                assert b"downloads.karahime.space/models/" not in path.read_bytes(), path


def test_only_declared_modules_ship(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name in ("karoki/extra.py", "karoki/pipeline.py", "web/other/index.html"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    assert source_files(tmp_path) == [tmp_path / "karoki/pipeline.py"]
