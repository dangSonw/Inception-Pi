"""Verified, reusable on-disk cache for the SAM Quality bundle."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile

from protocol import RUN

CACHE = RUN / "model-cache"
FORMAT = "ws-sam31-cache-v1"


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def prepare(bundle, seed=None):
    from app.bundle import inspect
    manifest = inspect(bundle, verify=False)
    key = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    CACHE.mkdir(mode=0o700, exist_ok=True)
    target = CACHE / key
    with (CACHE / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Only remove abandoned builds bearing our own marker.
        for old in CACHE.glob(".build-*"):
            marker = old / ".owned"
            if (not old.is_symlink() and old.is_dir() and not marker.is_symlink()
                    and marker.is_file() and marker.read_text() == FORMAT):
                shutil.rmtree(old)
        if target.exists():
            marker = target / "cache.json"
            try:
                meta = json.loads(marker.read_text())
                if meta["format"] != FORMAT or meta["key"] != key:
                    raise ValueError("Unknown cache format")
                for name, info in manifest["files"].items():
                    f = target / name
                    st = f.stat()
                    if f.is_symlink() or not f.is_file() or st.st_size != info["bytes"] or st.st_mtime_ns != meta["mtime"][name]:
                        raise ValueError("Cache changed")
                return target
            except (OSError, ValueError, KeyError) as exc:
                raise RuntimeError(f"Invalid model cache {target}; inspect before removing: {exc}") from exc
        work = Path(tempfile.mkdtemp(prefix=".build-", dir=CACHE))
        (work / ".owned").write_text(FORMAT)
        try:
            with zipfile.ZipFile(bundle) as archive:
                for name, info in manifest["files"].items():
                    if Path(name).name != name:
                        raise ValueError("Invalid bundle member")
                    dst = work / name
                    if seed is not None:
                        src = Path(seed) / name
                        if src.is_symlink() or not src.is_file() or sha(src) != info["sha256"]:
                            raise ValueError(f"Invalid seed member {name}")
                        os.link(src, dst)
                    else:
                        digest = hashlib.sha256()
                        with archive.open(name) as src, dst.open("wb") as out:
                            while chunk := src.read(1024 * 1024):
                                digest.update(chunk)
                                out.write(chunk)
                        if digest.hexdigest() != info["sha256"]:
                            raise ValueError(f"Invalid bundle member {name}")
            meta = {"format": FORMAT, "key": key,
                    "mtime": {name: (work / name).stat().st_mtime_ns for name in manifest["files"]}}
            (work / "cache.json").write_text(json.dumps(meta))
            os.rename(work, target)
        except BaseException:
            if work.exists():
                shutil.rmtree(work)
            raise
    return target


@contextlib.contextmanager
def cached_unpack(bundle):
    yield prepare(bundle)
