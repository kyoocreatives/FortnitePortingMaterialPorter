"""DXIL containers -> LLVM disassembly text, with the DirectX Shader Compiler (dxc.exe -dumpbin).

dxc comes with the Windows SDK (or set MP_DXC to one). Disassemblies are kept by content hash, so a master's shaders
are read once per machine."""
import glob
import hashlib
import os
import subprocess
import tempfile

_dxc = []


def dxc():
    """dxc.exe's path, or None."""
    if not _dxc:
        found = os.environ.get("MP_DXC")
        if not found or not os.path.isfile(found):
            roots = [os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)", os.environ.get("ProgramFiles") or r"C:\Program Files"]
            hits = []
            for r in roots:
                hits += glob.glob(os.path.join(r, "Windows Kits", "10", "bin", "*", "x64", "dxc.exe"))
            # the newest SDK first (folders are versions)
            found = sorted(hits, key=lambda p: [int(x) if x.isdigit() else 0 for x in p.split(os.sep)[-3].split(".")])[-1] if hits else None
        _dxc.append(found)
    return _dxc[0]


def cache_dir():
    from ..app_client import fetch_dir
    d = os.path.join(fetch_dir(), "dxil")
    os.makedirs(d, exist_ok=True)
    return d


def disassemble(container):
    """The disassembly of a DXIL container (bytes), or None without dxc."""
    if not container:
        return None
    key = hashlib.sha1(container).hexdigest()[:20]
    out = os.path.join(cache_dir(), key + ".ll")
    if os.path.exists(out):
        with open(out, encoding="utf-8", errors="replace") as f:
            return f.read()
    exe = dxc()
    if not exe:
        return None
    fd, src = tempfile.mkstemp(suffix=".dxil", dir=cache_dir())
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(container)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run([exe, "-dumpbin", src, "-Fc", out + ".tmp"], capture_output=True, timeout=60, creationflags=flags)
        if r.returncode != 0 or not os.path.exists(out + ".tmp"):
            return None
        os.replace(out + ".tmp", out)
    finally:
        try:
            os.remove(src)
        except OSError:
            pass
    with open(out, encoding="utf-8", errors="replace") as f:
        return f.read()
