# PyInstaller spec: one-file, windowed (no console) LINK-Hub-Rescue.exe.  Build with build.ps1 / build.bat on Windows.
# Corsair firmware is NOT bundled: the program downloads it from Corsair at run time.
import re

version = re.search(r'__version__ = "([^"]+)"', open("hubrescue/__init__.py").read()).group(1)
nums = tuple(int(x) for x in version.split(".")) + (0,)

from PyInstaller.utils.win32.versioninfo import (VSVersionInfo, FixedFileInfo, StringFileInfo, StringTable,
                                                 StringStruct, VarFileInfo, VarStruct)
vinfo = VSVersionInfo(
    ffi=FixedFileInfo(filevers=nums, prodvers=nums),
    kids=[StringFileInfo([StringTable("040904B0", [
        StringStruct("FileDescription", "LINK Hub Rescue"),
        StringStruct("ProductName", "LINK Hub Rescue"),
        StringStruct("FileVersion", version),
        StringStruct("ProductVersion", version),
        StringStruct("LegalCopyright", "MIT License. Not affiliated with Corsair."),
        StringStruct("OriginalFilename", "LINK-Hub-Rescue.exe")])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])])])

a = Analysis(["run_hubrescue.py"], pathex=["."], hiddenimports=["hid"],
             excludes=["pytest", "unittest", "pydoc", "email", "http.server", "xmlrpc", "sqlite3", "lib2to3",
                       "multiprocessing", "asyncio", "numpy"],
             noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],
          name="LINK-Hub-Rescue",
          console=False,                 # windowed
          icon=None,                     # optional: put an .ico path here
          version=vinfo,
          upx=False,
          runtime_tmpdir=None)
