#!/usr/bin/env python3
"""Zwei SolidCraft-Abläufe: DATEI ORDNER exportiert 3MF, DATEI erstellt eine Archivkopie."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from zipfile import BadZipFile, ZipFile


def inspect_components(cli, source):
    result = subprocess.run(
        [cli, "exec", "--in", str(source), "component.list",
         '{"compact":true,"bodies":true}'],
        stdout=subprocess.PIPE, check=True,
    )
    return json.loads(result.stdout)["components"]


def run_commands(cli, source, commands):
    # Die Befehle über stdin übergeben, auch bei sehr vielen Komponenten.
    payload = json.dumps({"commands": commands}).encode("utf-8")
    subprocess.run([cli, "run", "-", "--in", str(source)], input=payload,
                   stdout=subprocess.DEVNULL, check=True)


def mesh_name(name, used):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", unicodedata.normalize("NFC", name))
    stem = stem.strip(" .") or "Komponente"
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", stem.split(".")[0], re.I):
        stem = "_" + stem
    stem = stem.encode("utf-8")[:190].decode("utf-8", errors="ignore").rstrip(" .")
    unique = stem
    number = 1
    while unique.casefold() in used:
        number += 1
        unique = f"{stem}-{number}"
    used.add(unique.casefold())
    return unique + ".3mf"


def export_meshes(cli, source, folder):
    components = inspect_components(cli, source)
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        used = set()
        commands = []
        outputs = []
        for component in sorted(components, key=lambda item: item["id"]):
            name, bodies = component["name"], component["bodies"]
            if not isinstance(bodies, list) or not all(isinstance(b, str) for b in bodies):
                raise ValueError(f"Ungültige Körperliste für {name}.")
            if not bodies:
                print(f"Übersprungen (keine eigenen Körper): {name}", file=sys.stderr)
                continue
            path = Path(staging) / mesh_name(name, used)
            commands.append({"command": "file.export", "params": {
                "path": str(path), "format": "3mf", "quality": "finest",
                "objects": "component", "bodies": bodies,
            }})
            outputs.append(path)
        if not outputs:
            raise ValueError("Das Modell enthält keine Komponenten mit exportierbaren Körpern.")
        run_commands(cli, source, commands)
        for path in outputs:
            with ZipFile(path) as archive:
                if not any(n.lower().endswith(".model") for n in archive.namelist()):
                    raise ValueError(f"3MF ohne Modell: {path.name}")
        for path in outputs:
            target = folder / path.name
            path.replace(target)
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
    parser.add_argument("ordner", type=Path, nargs="?", help="Ausgabeordner für die 3MF-Dateien")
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
        export_meshes(cli, source, args.ordner.expanduser().resolve())


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, BadZipFile, subprocess.CalledProcessError) as exc:
        sys.exit(f"Fehler: {exc}")
