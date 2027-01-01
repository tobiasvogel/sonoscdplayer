#!/usr/bin/env python3
"""Save SolidCraft designs as JSON for Git, next to each .sc file.

Give one or more .sc files, folders (every .sc file directly in them), or both:
    python3 solidcraft_export.py "individual parts"
    python3 solidcraft_export.py SonosCDPlayer-3D-Parts.sc
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def export(cli, script, source):
    json_path = source.with_suffix(".json")
    # Saved in the same folder so relative model references stay valid.
    with tempfile.NamedTemporaryFile(dir=source.parent, prefix="sc-export-",
                                     suffix=".json", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        subprocess.run([cli, "run", str(script), "--in", str(source),
                        "--save", str(temporary)], check=True, stdout=subprocess.DEVNULL)
        if temporary.stat().st_size == 0:
            raise ValueError("SolidCraft produced an empty output")
        temporary.replace(json_path)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{source.name} → {json_path.name}")


def sc_files_in(given_path, parser):
    """The .sc files a command line argument names: the file itself or a folder's."""
    path = given_path.expanduser().resolve()
    if path.is_dir():
        return sorted(source_path for source_path in path.iterdir()
                      if source_path.suffix.lower() == ".sc" and source_path.is_file())
    if not path.is_file():
        parser.error(f"Not found: {given_path}")
    if path.suffix.lower() != ".sc":
        parser.error(f"Not a .sc file: {given_path}")
    return [path]


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+", type=Path, metavar="PATH",
                        help=".sc file or folder with .sc files (several allowed)")
    parser.add_argument("--cli", default="solidcraft-cli",
                        help="name or path of the SolidCraft command line program")
    args = parser.parse_args()
    sources = sorted({source_path for given_path in args.paths
                      for source_path in sc_files_in(given_path, parser)})
    if not sources:
        print("No .sc files found.")
        return 0
    json_paths = [source_path.with_suffix(".json") for source_path in sources]
    if len(set(json_paths)) != len(json_paths):
        parser.error("Several .sc files would give the same JSON file name.")
    cli = shutil.which(args.cli)
    if cli is None:
        parser.error("SolidCraft command line program not found. Give its path with --cli.")
    failed = 0
    with tempfile.TemporaryDirectory() as work_directory:
        script = Path(work_directory) / "commands.json"
        script.write_text('{"commands":[]}', encoding="utf-8")
        for source in sources:
            try:
                export(cli, script, source)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                print(f"Failed: {source.name}: {exc}", file=sys.stderr)
                failed += 1
    print(f"{len(sources) - failed} exported, {failed} failed.")
    return int(failed > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OSError as exc:
        sys.exit(f"File error: {exc}")
