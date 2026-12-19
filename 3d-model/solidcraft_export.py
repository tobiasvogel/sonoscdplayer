#!/usr/bin/env python3
"""SolidCraft-Designs eines Ordners als JSON für Git sichern."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def export(cli, script, source):
    target = source.with_suffix(".json")
    # Im selben Ordner speichern, damit relative Modellverweise gültig bleiben.
    with tempfile.NamedTemporaryFile(dir=source.parent, prefix="sc-export-",
                                     suffix=".json", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        subprocess.run([cli, "run", str(script), "--in", str(source),
                        "--save", str(temporary)], check=True, stdout=subprocess.DEVNULL)
        if temporary.stat().st_size == 0:
            raise ValueError("SolidCraft hat eine leere Ausgabe erzeugt")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{source.name} → {target.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ordner", type=Path, help="Ordner mit den .sc-Dateien")
    parser.add_argument("--cli", default="solidcraft-cli", help="Name oder Pfad zur SolidCraft-CLI")
    args = parser.parse_args()
    folder = args.ordner.expanduser().resolve()
    sources = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".sc" and p.is_file())
    if not sources:
        print("Keine .sc-Dateien im angegebenen Ordner.")
        return 0
    targets = [p.with_suffix(".json") for p in sources]
    if len(set(targets)) != len(targets):
        parser.error("Mehrere .sc-Dateien ergeben denselben JSON-Dateinamen.")
    cli = shutil.which(args.cli)
    if cli is None:
        parser.error("SolidCraft-CLI nicht gefunden. Bitte den Programmpfad mit --cli angeben.")
    failed = 0
    with tempfile.TemporaryDirectory() as work:
        script = Path(work) / "commands.json"
        script.write_text('{"commands":[]}', encoding="utf-8")
        for source in sources:
            try:
                export(cli, script, source)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                print(f"Fehler bei {source.name}: {exc}", file=sys.stderr)
                failed += 1
    print(f"{len(sources) - failed} exportiert, {failed} fehlgeschlagen.")
    return int(failed > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OSError as exc:
        sys.exit(f"Dateifehler: {exc}")
