# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import (
    collect_data_files, collect_delvewheel_libs_directory, collect_submodules, copy_metadata,
)

datas = [('data/provinces.gpkg', 'data'), ('src/img/*.png', 'src/img')]
datas += collect_data_files('asf_search')
datas += copy_metadata('asf_search')
datas += collect_data_files('rasterio')
datas, binaries = collect_delvewheel_libs_directory('rasterio', datas=datas)
datas += collect_data_files('pyogrio')
datas, binaries = collect_delvewheel_libs_directory('pyogrio', datas=datas, binaries=binaries)


a = Analysis(
    ['index.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=(
        collect_submodules('rasterio', filter=lambda name: not name.startswith('rasterio.rio'))
        + collect_submodules('pyogrio', filter=lambda name: not name.startswith('pyogrio.tests'))
    ),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'IPython', 'matplotlib', 'pandas', 'pytest', 'scipy', 'torch', 'torchvision',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='ASF-DEM-Downloader',
    icon='src/img/logo.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
