"""One deployable Quality package containing unmodified A733 vendor networks.

The .nb suffix is a project bundle convention, NOT a monolithic VIPLite NBG.
Only the verified inner VPMN files are passed to VIPLite.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import zipfile

STAGES = {"stem": 8, "block": 8, "vit01": 8, "vit04": 8, "vit08": 8,
          "vit12": 8, "vit16": 8, "vit20": 8, "vit24": 16, "vit28": 16,
          "neck": 16, "decoder": 16}
FILES = [f"{name}_int{bits}.{ext}" for name, bits in STAGES.items()
         for ext in ("nb", "json")] + ["initial.npz", "prompt.npz"]
FORMAT = "sam31-quality-bundle-v1"


def digest(path):
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def inspect(path, verify=True):
    with zipfile.ZipFile(path) as archive:
        if sorted(archive.namelist()) != sorted(FILES + ["manifest.json"]):
            raise ValueError("Unexpected or duplicate bundle members")
        manifest = json.loads(archive.read("manifest.json"))
        if manifest.get("format") != FORMAT or manifest.get("stages") != STAGES:
            raise ValueError("Not the canonical SAM 3.1 Quality package")
        if set(manifest.get("files", {})) != set(FILES):
            raise ValueError("Incomplete manifest")
        for name in FILES:
            info = archive.getinfo(name)
            expected = manifest["files"][name]
            if info.file_size != expected["bytes"] or not 0 < info.file_size < 2_000_000_000:
                raise ValueError(f"Invalid bundle size: {name}")
            if verify:
                with archive.open(name) as file:
                    actual = hashlib.file_digest(file, "sha256").hexdigest()
                if actual != expected["sha256"]:
                    raise ValueError(f"Corrupted bundle member: {name}")
            if name.endswith(".nb"):
                with archive.open(name) as file:
                    header = file.read(12)
                if header[:4] != b"VPMN" or int.from_bytes(header[8:12], "little") != 0x1000003B:
                    raise ValueError(f"Wrong NPU target: {name}")
        return manifest


def pack(source, target, checkpoint):
    source, target = Path(source), Path(target)
    for name in FILES:
        if not (source / name).is_file():
            raise FileNotFoundError(source / name)
    manifest = {"format": FORMAT, "model": "SAM 3.1 Quality", "input_size": 336,
                "target": "A733 VIP9000 0x1000003B", "stages": STAGES,
                "checkpoint_sha256": digest(checkpoint),
                "single_object_crop": 2, "multi_object_crop": 0,
                "files": {name: {"bytes": (source / name).stat().st_size,
                                 "sha256": digest(source / name)} for name in FILES}}
    temp = target.with_suffix(".part")
    try:
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_STORED, allowZip64=True) as archive:
            for name in FILES:
                # Stable metadata makes repeated exports byte-for-byte reproducible.
                with archive.open(zipfile.ZipInfo(name), "w", force_zip64=True) as out:
                    with (source / name).open("rb") as src:
                        shutil.copyfileobj(src, out, 1024 * 1024)
            archive.writestr(zipfile.ZipInfo("manifest.json"), json.dumps(manifest, sort_keys=True, indent=2))
        inspect(temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return manifest


@contextmanager
def unpack(path):
    inspect(path)
    # Private per-process temporary files, removed on orderly shutdown. No model cache in project.
    with tempfile.TemporaryDirectory(prefix="sam31-quality-") as directory:
        with zipfile.ZipFile(path) as archive:
            for name in FILES:
                with archive.open(name) as src, (Path(directory) / name).open("wb") as out:
                    shutil.copyfileobj(src, out)
        yield Path(directory)
