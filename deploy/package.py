"""Build the stand-alone migration bundle from an explicit file list."""

import gzip
import sys
import tarfile
from pathlib import Path

here = Path(__file__).resolve().parent
with (
    open(sys.argv[1], "wb") as target,
    gzip.GzipFile(filename="", mode="wb", fileobj=target, mtime=0) as compressed,
    tarfile.open(fileobj=compressed, mode="w") as archive,
):
    for name in (
        "install.py",
        "maintenance.py",
        "probes.sh",
        "update.sh",
        "limits.conf",
        "authcheck.py",
        "INSTALL.md",
    ):
        path = here / name
        if not path.is_file() or path.is_symlink() or b"\r" in path.read_bytes():
            raise ValueError(f"Expected a regular LF text file: {name}")
        member = tarfile.TarInfo(
            "caddy-install/" + ("README.md" if name == "INSTALL.md" else name)
        )
        member.size = path.stat().st_size
        member.mode = 0o600
        with path.open("rb") as stream:
            archive.addfile(member, stream)
