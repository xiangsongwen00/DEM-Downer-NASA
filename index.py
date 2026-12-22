import os
import sys
from importlib.util import find_spec
from pathlib import Path


def main():
    rasterio_spec = find_spec("rasterio")
    bundled_proj = rasterio_spec and rasterio_spec.origin and (
        Path(rasterio_spec.origin).parent / "proj_data" / "proj.db"
    ).is_file()
    if getattr(sys, "frozen", False) or bundled_proj:
        # The wheel libraries each ship matching GIS data. Host installations
        # can set these variables to incompatible versions of those files.
        for name in ("PROJ_DATA", "PROJ_LIB", "GDAL_DATA", "GDAL_DRIVER_PATH"):
            os.environ.pop(name, None)

    from src.app import main as run

    run()


if __name__ == "__main__":
    main()
