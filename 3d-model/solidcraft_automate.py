#!/usr/bin/env python3
"""Two SolidCraft tasks.

FILE FOLDER exports the whole model as one 3MF file into FOLDER;
FILE alone saves an archive copy without model cache next to it.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile


def run_commands(cli, source, commands):
    payload = json.dumps({"commands": commands}).encode("utf-8")
    subprocess.run([cli, "run", "-", "--in", str(source)], input=payload,
                   stdout=subprocess.DEVNULL, check=True)


def export_3mf(cli, source, folder):
    folder.mkdir(parents=True, exist_ok=True)
    model_path = folder / source.with_suffix(".3mf").name
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        staged = Path(staging) / model_path.name
        run_commands(cli, source, [{"command": "file.export", "params": {
            "path": str(staged), "format": "3mf", "quality": "finest",
            "objects": "component",
        }}])
        with ZipFile(staged) as archive:
            if not any(name.lower().endswith(".model") for name in archive.namelist()):
                raise ValueError(f"3MF file without a model: {model_path.name}")
        staged.replace(model_path)
    print(model_path)


def save_without_cache(cli, source):
    archive_path = source.with_name(source.stem + "-nocache.sc")
    # Saved in the target folder so relative references are right after the rename.
    file_descriptor, temporary = tempfile.mkstemp(prefix="sc-archive-", suffix=".sc",
                                                  dir=source.parent)
    os.close(file_descriptor)
    staged = Path(temporary)
    try:
        run_commands(cli, source, [{"command": "file.save_as", "params": {
            "path": str(staged), "format": "container", "compression": "compact",
            "cache": False, "preview": False, "also_export": [],
        }}])
        with ZipFile(staged) as archive:
            names = archive.namelist()
            if "document.json" not in names or any(name.startswith("cache/") for name in names):
                raise ValueError("The saved container has no document or still holds model cache.")
        staged.replace(archive_path)
        print(archive_path)
    finally:
        staged.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", type=Path, help="SolidCraft file (.sc)")
    parser.add_argument("folder", type=Path, nargs="?", help="output folder for the 3MF file")
    parser.add_argument("--cli", default="solidcraft-cli",
                        help="name or path of the SolidCraft command line program")
    args = parser.parse_args()
    source = args.file.expanduser().absolute()
    if source.suffix.lower() != ".sc" or not source.is_file():
        parser.error(f"Not a readable .sc file: {source}")
    cli = shutil.which(args.cli)
    if cli is None:
        parser.error("SolidCraft command line program not found. Give its path with --cli.")
    if args.folder is None:
        save_without_cache(cli, source)
    else:
        export_3mf(cli, source, args.folder.expanduser().resolve())


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, BadZipFile, subprocess.CalledProcessError) as exc:
        sys.exit(f"Error: {exc}")
