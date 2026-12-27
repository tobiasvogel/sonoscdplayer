#!/usr/bin/env python3
"""Export each component's geometry at its assembly placements and pack it for the web."""

import argparse
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path


def inventory(cli, design):
    reply = subprocess.check_output([
        cli, "exec", "--in", str(design), "component.list", "{}",
    ])
    return {item["id"]: item for item in json.loads(reply)["components"]}


def run_design(cli, design, commands):
    payload = json.dumps({"commands": commands}).encode("utf-8")
    subprocess.run([cli, "run", "-", "--in", str(design)], input=payload,
                   stdout=subprocess.DEVNULL, check=True)


def verify_isolation(original, saved, component_id):
    # Check both the body selection and the placement chain after reopening the file.
    for key, item in saved.items():
        expected = original[component_id]["bodies"] if key == component_id else []
        if sorted(item["bodies"]) != sorted(expected):
            raise ValueError("The reopened design contains unexpected bodies.")
    pending = [component_id]
    checked = set()
    while pending:
        key = pending.pop()
        if key in checked:
            continue
        checked.add(key)
        before = original[key]["occurrences"]
        after = {occ["id"]: occ for occ in saved[key]["occurrences"]}
        if set(after) != {occ["id"] for occ in before}:
            raise ValueError("The component's assembly placements changed.")
        for occ in before:
            copy = after[occ["id"]]
            if copy["parent"] != occ["parent"] or not same_matrix(occ["transform"], copy["transform"]):
                raise ValueError("An assembly transform changed during isolation.")
            pending.append(occ["parent"])


def same_matrix(left, right):
    a = [x for column in left for x in column]
    b = [x for column in right for x in column]
    return len(a) == len(b) == 16 and all(
        math.isclose(x, y, rel_tol=1e-12, abs_tol=1e-9) for x, y in zip(a, b)
    )


def output_name(component, used):
    name = unicodedata.normalize("NFC", component["name"])
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.encode("utf-8")[:180].decode("utf-8", errors="ignore").strip(" .") or "Component"
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", name.split(".")[0], re.I):
        name = "_" + name
    candidate = name
    while candidate.casefold() in used:
        candidate += "-" + str(component["id"])
    used.add(candidate.casefold())
    return candidate + ".glb"


def check_glb(path):
    with path.open("rb") as stream:
        header = stream.read(20)
        if len(header) != 20:
            raise ValueError(f"Incomplete GLB: {path}")
        magic, version, size, count, kind = struct.unpack("<4sIII4s", header)
        if (magic, version, size, kind) != (b"glTF", 2, path.stat().st_size, b"JSON") or count > size - 20:
            raise ValueError(f"Invalid GLB header: {path}")
        scene = json.loads(stream.read(count))
        if not any(mesh.get("primitives") for mesh in scene.get("meshes", [])):
            raise ValueError(f"No mesh geometry in {path.name}.")


def export_component(cli, packer, flags, source, original, part, work, packed):
    isolated = work / "component.sc"
    raw = work / "scene.glb"
    commands = []
    # Remove other geometry at the end of the timeline, keeping the assembly frames.
    for key, other in original.items():
        if key != part["id"] and other["bodies"]:
            commands.append({"command": "component.activate", "params": {"component": key}})
            commands.append({"command": "solid.remove", "params": {"bodies": other["bodies"]}})
    commands.extend([
        {"command": "component.activate", "params": {"component": 0}},
        {"command": "file.save_as", "params": {"path": str(isolated), "format": "container",
                                               "cache": False, "also_export": []}},
    ])
    run_design(cli, source, commands)
    verify_isolation(original, inventory(cli, isolated), part["id"])
    run_design(cli, isolated, [{"command": "file.export", "params": {
        "path": str(raw), "format": "glb",
    }}])
    check_glb(raw)
    subprocess.run([packer, "-i", str(raw), "-o", str(packed), "-tw", "-c", *flags], check=True)
    check_glb(packed)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__,
        epilog="Append -- followed by extra gltfpack arguments, for example: -- -kn -vp 16")
    parser.add_argument("design", type=Path, help="Input SolidCraft .sc file")
    parser.add_argument("output", type=Path, help="Directory for the packed GLB files")
    parser.add_argument("--cli", default="solidcraft-cli", help="SolidCraft CLI executable")
    parser.add_argument("--gltfpack", default="gltfpack", help="gltfpack executable")
    split = argv.index("--") if "--" in argv else len(argv)
    args, flags = parser.parse_args(argv[:split]), argv[split + 1:]
    if "-i" in flags or "-o" in flags:
        parser.error("Input and output paths are managed by this script.")
    source = args.design.expanduser().resolve()
    if not source.is_file() or source.suffix.lower() != ".sc":
        parser.error(f"Expected a SolidCraft .sc file: {source}")
    for exe in [args.cli, args.gltfpack]:
        if not shutil.which(exe):
            parser.error(f"Executable not found: {exe}")
    original = inventory(args.cli, source)
    parts = [p for p in original.values() if p["bodies"]]
    if not parts:
        raise ValueError("No components with their own bodies found.")
    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".solidcraft-web-", dir=output) as tmp:
        stage = Path(tmp)
        used = set()
        ready = []
        for part in sorted(parts, key=lambda p: p["id"]):
            packed = stage / output_name(part, used)
            print(f"Exporting {part['name']} -> {packed.name}", flush=True)
            with tempfile.TemporaryDirectory(dir=stage) as work:
                export_component(args.cli, args.gltfpack, flags, source, original,
                                 part, Path(work), packed)
            ready.append(packed)
        for packed in ready:
            packed.replace(output / packed.name)
    print(f"Exported {len(parts)} GLB file(s) to {output}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Export failed: {error}")
