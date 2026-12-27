"""Create editable project files without inheriting release directory permissions."""

import shutil
import stat
from pathlib import Path

from .common import mkdir
from .errors import require


def copy_template(source: Path, target: Path, *, exclude=()):
    require(stat.S_ISDIR(source.lstat().st_mode), "ordinary template directory")
    mkdir(target)
    for entry in source.iterdir():
        if entry.name in exclude:
            continue
        dest = target / entry.name
        mode = entry.lstat().st_mode
        if stat.S_ISDIR(mode):
            copy_template(entry, dest, exclude=exclude)
        else:
            require(stat.S_ISREG(mode), "regular template file")
            with entry.open("rb") as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)
            dest.chmod(0o600 | (mode & 0o111))
