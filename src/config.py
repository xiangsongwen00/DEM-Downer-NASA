import configparser
import re
import tempfile
from pathlib import Path


DEFAULTS = {
    "username": "xsw00",
    "password": "",
    "output_dir": "out",
    "boundary_file": "",
    "skip_existing": "yes",
    "product": "RTC_HI_RES",
    "clip_mosaic": "yes",
}


def read_settings(path, section="settings"):
    parser = configparser.ConfigParser(interpolation=None)
    content = path.read_text(encoding="utf-8-sig")
    if section == "defaults":
        sections = re.split(r"(?m)(?=^\[)", content)
        content = next((part for part in sections if part.startswith("[defaults]")), "[defaults]\n")
    parser.read_string(content)
    return {key: parser[section].get(key, value) for key, value in DEFAULTS.items()}


def write_settings(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    parser = configparser.ConfigParser(interpolation=None)
    parser["settings"] = values
    if path.exists():
        parser["defaults"] = read_settings(path, "defaults")
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / "config.ini"
        with temporary.open("w", encoding="utf-8") as stream:
            parser.write(stream)
        temporary.replace(path)
