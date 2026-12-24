#!/usr/bin/env python3
"""Zwei SolidCraft-Abläufe: DATEI ORDNER exportiert das gesamte Modell als eine 3MF-Datei, DATEI erstellt eine Archivkopie."""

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
    target = folder / source.with_suffix(".3mf").name
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        staged = Path(staging) / target.name
        run_commands(cli, source, [{"command": "file.export", "params": {
            "path": str(staged), "format": "3mf", "quality": "finest",
            "objects": "component",
        }}])
        with ZipFile(staged) as archive:
            if not any(name.lower().endswith(".model") for name in archive.namelist()):
                raise ValueError(f"3MF ohne Modell: {target.name}")
        staged.replace(target)
    print(target)


def save_nocache(cli, source):
    target = source.with_name(source.stem + "-nocache.sc")
    # Im Zielordner speichern, damit relative Verweise nach dem Umbenennen stimmen.
    fd, temporary = tempfile.mkstemp(prefix="sc-archiv-", suffix=".sc", dir=source.parent)
    os.close(fd)
    staged = Path(temporary)
    try:
        run_commands(cli, source, [{"command": "file.save_as", "params": {
            "path": str(staged), "format": "container", "compression": "compact",
            "cache": False, "preview": False, "also_export": [],
        }}])
        with ZipFile(staged) as archive:
            names = archive.namelist()
            if "document.json" not in names or any(n.startswith("cache/") for n in names):
                raise ValueError("Der erzeugte Container enthält kein Dokument oder noch Modell-Cache.")
        staged.replace(target)
        print(target)
    finally:
        staged.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datei", type=Path, help="SolidCraft-Datei (.sc)")
    parser.add_argument("ordner", type=Path, nargs="?", help="Ausgabeordner für die 3MF-Datei")
    parser.add_argument("--cli", default="solidcraft-cli", help="Programmname oder Pfad zur SolidCraft-CLI")
    args = parser.parse_args()
    source = args.datei.expanduser().absolute()
    if source.suffix.lower() != ".sc" or not source.is_file():
        parser.error(f"Keine lesbare .sc-Datei: {source}")
    cli = shutil.which(args.cli)
    if cli is None:
        parser.error("SolidCraft-CLI nicht gefunden. Programmpfad mit --cli angeben.")
    if args.ordner is None:
        save_nocache(cli, source)
    else:
        export_3mf(cli, source, args.ordner.expanduser().resolve())


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, BadZipFile, subprocess.CalledProcessError) as exc:
        sys.exit(f"Fehler: {exc}")
