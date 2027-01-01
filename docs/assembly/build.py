#!/usr/bin/env python3
"""Validate localized Markdown and shared YAML, then build PDF manuals."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parent
LABELS = {
    "title", "language", "draft", "cover_subtitle", "cover_caption", "contents",
    "author_label", "website_label", "repository_label",
    "intro", "important_notices", "bom", "bom_caption", "step", "required", "part", "quantity",
    "specification", "evidence", "unknown", "source_bom", "example", "pending",
    "maintainer", "cad_preview", "approved_drawing", "note", "warning", "check",
    "insert_legend", "source_revision", "skip_a", "pending_sheet",
}
EVIDENCE = {"source_bom", "example", "pending", "maintainer", "model"}
CHECKLIST_IDS = ("purchase", "fasteners", "fabrication", "tools")


class ValidationError(ValueError):
    """Indicate invalid or incomplete manual sources."""


def require(condition: bool, message: str) -> None:
    """Raise a readable error for invalid input."""
    if not condition:
        raise ValidationError(message)


def yaml_file(root: Path, filename: str) -> dict:
    """Load a YAML mapping."""
    path = root / filename
    require(path.is_file(), f"Missing file: {filename}")
    result = yaml.safe_load(path.read_text(encoding="utf-8"))
    require(isinstance(result, dict), f"Expected mapping: {filename}")
    return result


def asset(root: Path, filename: str) -> None:
    """Require an existing image named under assets/ that stays inside the repository.

    An entry in assets/ may be a symbolic link to a file elsewhere in the
    repository (the logo lives in docs/), never to a file outside it.
    """
    require(isinstance(filename, str) and filename.startswith("assets/")
            and ".." not in Path(filename).parts,
            f"Invalid asset path: {filename}")
    repository = root.resolve().parent.parent
    path = (root / filename).resolve()
    require(path.is_relative_to(repository) and path.is_file(),
            f"Missing or unsafe asset: {filename}")
    require(path.suffix.lower() in {".png", ".jpg", ".jpeg", ".svg"},
            f"Unsupported image: {filename}")


def localized(value: dict, languages: list, where: str) -> None:
    """Require a nonempty translated value for all configured languages."""
    require(isinstance(value, dict), f"Invalid translation mapping: {where}")
    for lang in languages:
        require(isinstance(value.get(lang), str) and bool(value[lang].strip()),
                f"Missing translation: {where}/{lang}")


def collect_checklists(root: Path, languages: list, parts: dict, steps: list) -> tuple[dict, list]:
    """Validate the two enclosure branches, checklist references and counts."""
    variants = yaml_file(root, "data/variants.yaml")["variants"]
    require(isinstance(variants, dict) and set(variants) == {"printed", "metal"},
            "Expected printed and metal enclosure variants")
    require(len({v["code"] for v in variants.values()}) == len(variants),
            "Duplicate variant code")
    for key, variant in variants.items():
        require(isinstance(variant["code"], str) and len(variant["code"]) == 1,
                f"Invalid variant code: {key}")
        localized(variant["name"], languages, f"variant {key} name")
        localized(variant["description"], languages, f"variant {key} description")
    steps_by_id = {step["id"]: step for step in steps}
    for step in steps:
        selected = step.get("variants")
        require(isinstance(selected, list) and bool(selected) and
                len(set(selected)) == len(selected) and set(selected) <= set(variants),
                f"Invalid step variants: {step['id']}")
    lists = yaml_file(root, "data/checklists.yaml")["checklists"]
    require(tuple(c["id"] for c in lists) == CHECKLIST_IDS,
            "Expected four ordered checklists")
    for page in lists:
        seen = set()
        for group in page["groups"]:
            variant = group.get("variant")
            require(variant is None or variant in variants, "Unknown checklist variant")
            localized(group["title"], languages, page["id"] + " group title")
            for item in group["entries"]:
                id = item["id"]
                require(id in parts, f"Unknown checklist part: {id}")
                require((variant, id) not in seen, f"Duplicate checklist part: {id}")
                seen.add((variant, id))
                qty = item["qty"]
                require(qty is None or (type(qty) is int and qty > 0),
                        f"Invalid checklist quantity: {id}")
                require(item.get("status") in {None, "optional", "pending", "suggested"},
                        f"Invalid checklist status: {id}")
                if "note" in item:
                    localized(item["note"], languages, f"checklist {id} note")
                if "from_scope" in item:
                    scope = item["from_scope"]
                    require(qty is None and scope in {"shared", "printed", "metal"}, f"Invalid quantity scope: {id}")
                    selected = [st for st in steps if
                                (set(st["variants"]) == set(variants) if scope == "shared" else st["variants"] == [scope])]
                    amounts = [p["qty"] for st in selected for p in st["parts"] if p["id"] == id]
                    require(amounts and all(a is not None for a in amounts), f"Missing scope quantities: {id}")
                    item["qty"] = sum(amounts)
                    item["minimum"] = True
                if "from_step" in item:
                    require(qty is None and item["from_step"] in steps_by_id,
                            f"Invalid checklist step quantity reference: {id}")
                    amounts = [p["qty"] for p in steps_by_id[item["from_step"]]["parts"]
                               if p["id"] == id]
                    require(len(amounts) == 1 and amounts[0] is not None,
                            f"Missing step quantity for {id}")
                    item["qty"] = amounts[0]
                    item["minimum"] = True
    return variants, lists


def checklist_strings(root: Path, lang: str) -> dict:
    """Load translated checklist titles, labels and footnotes."""
    d = yaml_file(root, f"locales/{lang}/checklists.yaml")
    for type_ in ("title", "subtitle", "note"):
        for id in CHECKLIST_IDS:
            require(isinstance(d[type_].get(id), str) and d[type_][id].strip(),
                    f"Missing checklist translation: {lang}/{type_}/{id}")
    for key in ("check", "item", "details", "quantity", "unknown", "optional",
                "pending", "suggested", "choose", "common", "part_all",
                "scope", "minimum"):
        require(isinstance(d.get(key), str) and d[key].strip(),
                f"Missing checklist label: {lang}/{key}")
    return d


def collect(root: Path = ROOT, allow_missing_images: bool = False) -> tuple[dict, dict, list, dict]:
    """Validate all configured locales, images, identifiers and quantities."""
    manual = yaml_file(root, "manual.yaml")
    languages = manual["languages"]
    require(isinstance(languages, list) and bool(languages), "No languages configured")
    require(all(isinstance(x, str) and re.fullmatch(r"[a-z]{2}", x)
                for x in languages), "Use two-letter locale codes")
    require(len(set(languages)) == len(languages), "Duplicate languages")
    require(manual["primary_language"] in languages, "Invalid primary language")
    require(manual["status"] == "draft", "Prototype only supports draft status")
    for key in ("project", "version", "author"):
        require(isinstance(manual[key], str) and bool(manual[key].strip()), f"Missing {key}")
    for key in ("website", "repository"):
        value = manual.get(key)
        require(isinstance(value, str) and value.strip() == value,
                f"Missing or invalid URL: {key}")
        url = urlsplit(value)
        require(url.scheme == "https" and bool(url.hostname) and not url.username
                and not url.password and not any(c.isspace() for c in value),
                f"Missing or invalid HTTPS URL: {key}")
    for key in ("cover", "logo"):
        asset(root, manual[key])
    parts = yaml_file(root, "data/parts.yaml")["parts"]
    step_data = yaml_file(root, "data/steps.yaml")
    steps = step_data["steps"]
    manual["chapters"] = step_data["chapters"]
    for key, title in manual["chapters"].items():
        localized(title, languages, f"chapter {key}")
    require(isinstance(parts, dict) and bool(parts), "No parts defined")
    require(isinstance(steps, list) and bool(steps), "No steps defined")
    for identifier, part in parts.items():
        require(isinstance(identifier, str) and re.fullmatch(r"[a-z0-9_]+", identifier),
                f"Invalid part ID: {identifier}")
        require(part["evidence"] in EVIDENCE, f"Invalid evidence: {identifier}")
        require(isinstance(part["specification"], str), f"Invalid specification: {identifier}")
        for lang in languages:
            require(isinstance(part["name"].get(lang), str) and part["name"][lang].strip(),
                    f"Missing part translation: {identifier}/{lang}")
    ids = []
    for step in steps:
        identifier = step["id"]
        require(isinstance(identifier, str) and re.fullmatch(r"[0-9]{2,}[A-Z]?\.[0-9]+", identifier),
                f"Invalid step ID: {identifier}")
        ids.append(identifier)
        require(step["chapter"] in manual["chapters"], f"Unknown chapter: {identifier}")
        require(step["image_status"] in {"approved_drawing", "pending"}, f"Unknown image status: {identifier}")
        localized(step["subtitle"], languages, identifier + " subtitle")
        if "warning_before" in step:
            localized(step["warning_before"], languages, identifier + " warning_before")
        if "warning_image" in step:
            filename = step["warning_image"]
            require("warning_before" in step, f"Warning image needs warning text: {identifier}")
            require(isinstance(filename, str) and
                    re.fullmatch(rf"assets/steps/{re.escape(identifier)}/warning-[0-9]{{2}}\.png", filename) is not None,
                    f"Invalid warning image path: {identifier}")
            if not allow_missing_images or (root / filename).exists():
                asset(root, filename)
        for lang in languages:
            require(isinstance(step["captions"].get(lang), list) and
                    all(isinstance(c, str) and c.strip() for c in step["captions"][lang]),
                    f"Invalid captions: {identifier}/{lang}")
        if "figure_layout" in step:
            require(step["figure_layout"] == "overview_details"
                    and step["image_status"] != "pending"
                    and isinstance(step.get("images"), list) and len(step["images"]) == 3
                    and "figure_height_mm" not in step,
                    f"Invalid figure layout: {identifier}")
        if "figure_height_mm" in step:
            height = step["figure_height_mm"]
            require(step["image_status"] != "pending" and type(height) is int
                    and 1 <= height <= 120, f"Invalid figure height: {identifier}")
        if step["image_status"] != "pending":
            images = step["images"]
            require(isinstance(images, list) and images and len(set(images)) == len(images), f"Invalid images: {identifier}")
            for lang in languages:
                require(len(images) == len(step["captions"][lang]), f"Image/caption mismatch: {identifier}/{lang}")
            for filename in images:
                require(re.fullmatch(r"assets/steps/[0-9]{2,}[A-Z]?\.[0-9]+/view-[0-9]{2}\.png", filename) is not None, f"Invalid image path: {filename}")
                if not allow_missing_images or (root / filename).exists():
                    asset(root, filename)
            # Provenance only: the original drafts are not part of the repository.
            require(isinstance(step.get("source"), str) and bool(step["source"].strip())
                    and type(step.get("source_page")) is int and step["source_page"] > 0,
                    f"Missing drawing provenance: {identifier}")
        else:
            require("image" not in step and "images" not in step and not step["parts"], f"Pending step cannot contain an illustration or quantities: {identifier}")
        seen = set()
        for item in step["parts"]:
            part_id, qty = item["id"], item["qty"]
            require(part_id in parts, f"Unknown part {part_id} in step {identifier}")
            require(part_id not in seen, f"Duplicate part {part_id} in step {identifier}")
            seen.add(part_id)
            require(qty is None or (type(qty) is int and qty > 0),
                    f"Invalid quantity: {identifier}/{part_id}")
    require(len(ids) == len(set(ids)), "Duplicate step IDs")
    manual["variants"], manual["checklists"] = collect_checklists(root, languages, parts, steps)
    locales = {}
    for lang in languages:
        strings = yaml_file(root, f"locales/{lang}/strings.yaml")
        for key in LABELS:
            require(isinstance(strings.get(key), str) and strings[key].strip(),
                    f"Missing string: {lang}/{key}")
        require(set(strings["step_titles"]) == set(ids), f"Step-title mismatch: {lang}")
        for identifier in ids:
            require(isinstance(strings["step_titles"][identifier], str)
                    and strings["step_titles"][identifier].strip(),
                    f"Missing title: {lang}/{identifier}")
        for filename in ["introduction.md", "important-notices.md", *(f"step-{i}.md" for i in ids)]:
            path = root / "locales" / lang / filename
            require(path.is_file() and path.read_text(encoding="utf-8").strip(),
                    f"Missing or empty translation: {lang}/{filename}")
        strings["checklists"] = checklist_strings(root, lang)
        locales[lang] = strings
    return manual, parts, steps, locales


def totals(steps: list) -> list:
    """Sum newly required items; any unknown quantity makes the total unknown."""
    counts = Counter()
    unknown = set()
    for step in steps:
        for item in step["parts"]:
            identifier = item["id"]
            counts[identifier] += item["qty"] or 0
            if item["qty"] is None:
                unknown.add(identifier)
    return [{"id": identifier, "qty": None if identifier in unknown else qty}
            for identifier, qty in counts.items()]


def convert_markdown(path: Path, root: Path = ROOT) -> str:
    """Use Pandoc's Typst writer and shared callout filter."""
    require(shutil.which("pandoc") is not None, "Pandoc 3.1.11+ is required")
    result = subprocess.run(
        ["pandoc", "--from=markdown+fenced_divs-raw_attribute-raw_html",
         "--to=typst", "--wrap=none", "--lua-filter",
         str(root / "templates/callouts.lua"), str(path)],
        cwd=root, check=True, capture_output=True, text=True, encoding="utf-8",
    )
    return result.stdout


def source_for(lang: str, steps: list, root: Path = ROOT) -> str:
    """Compose the Typst document; all prose is converted from Markdown."""
    intro = convert_markdown(root / "locales" / lang / "introduction.md", root)
    notices = convert_markdown(root / "locales" / lang / "important-notices.md", root)
    sections = [
        '#import "/templates/manual.typ": *',
        '#let d = json("data.json")',
        '#let s = d.strings',
        '#let notice(kind, body) = notice-box(s, kind, body)',
        '#show: setup.with(d, s)',
        '#cover(d, s)',
        '#pagebreak()',
        '#outline(title: text(size: 25pt, weight: "bold", s.contents), depth: 1)',
        '#v(13pt)',
        '#heading(level: 1, s.intro)',
        intro,
        '#pagebreak()',
        '#heading(level: 1, s.important_notices)',
        notices,
    ]
    for index, _ in enumerate(CHECKLIST_IDS):
        sections += ['#pagebreak()', f'#checklist-page(d, s, d.checklists.at({index}))']

    for index, step in enumerate(steps):
        body = convert_markdown(root / "locales" / lang / f"step-{step['id']}.md", root)
        sections += ['#pagebreak()'] + [f'#technical-sheet(d, s, d.steps.at({index}))[',
                     body, ']']
    return "\n\n".join(sections) + "\n"


def build(lang: str, manual: dict, parts: dict, steps: list, strings: dict,
          version: str, root: Path = ROOT) -> Path:
    """Compile a locale using the pinned Typst Python binding."""
    import typst

    data = {**manual, "lang": lang, "parts": parts, "steps": steps,
            "strings": strings, "total": totals(steps), "version": version}
    work = root / ".build" / lang
    work.mkdir(parents=True, exist_ok=True)
    (work / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    source = work / "manual.typ"
    source.write_text(source_for(lang, steps, root), encoding="utf-8")
    dist = root / "dist"
    dist.mkdir(exist_ok=True)
    out = dist / f"SonosCDPlayer-Assembly-{lang.upper()}.pdf"
    with tempfile.TemporaryDirectory(dir=dist) as tmp:
        draft = Path(tmp) / out.name
        typst.compile(str(source), output=str(draft), root=str(root))
        draft.replace(out)
    return out


def main() -> int:
    """Run validation or generate one or all language versions."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true", help="Build all configured locales")
    mode.add_argument("--lang", help="Build one locale")
    mode.add_argument("--check", action="store_true", help="Validate all sources without PDF")
    parser.add_argument("--allow-missing-images", action="store_true", help="Check sources before PNGs are supplied (only with --check)")
    parser.add_argument("--version", help="Override the printed document version")
    args = parser.parse_args()
    try:
        require(not args.allow_missing_images or args.check, "Missing images allowed only for --check")
        manual, parts, steps, locales = collect(allow_missing_images=args.allow_missing_images)
        version = args.version or manual["version"]
        require(bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", version)),
                "Invalid document version")
        if args.check:
            for lang in locales:
                source_for(lang, steps)
            print("OK: all sources and Markdown conversions")
            return 0
        langs = manual["languages"] if args.all else [args.lang]
        require(all(lang in locales for lang in langs), "Unsupported language")
        for lang in langs:
            print(f"Built {build(lang, manual, parts, steps, locales[lang], version).name}")
        return 0
    except (ValidationError, KeyError, TypeError, OSError, yaml.YAMLError,
            subprocess.CalledProcessError, ImportError, RuntimeError) as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError):
            print(exc.stderr, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
