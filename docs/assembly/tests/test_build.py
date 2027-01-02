"""Regression tests for the assembly-document build, independent of hardware."""
import shutil
import struct
import tempfile
import zlib
import unittest
from pathlib import Path

import build
import yaml


def one_pixel_png() -> bytes:
    """A valid 1×1 grey PNG (Typst checks the chunk checksums)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    header = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"\x00\x80")) + chunk(b"IEND", b""))


class BuildTests(unittest.TestCase):
    """Test source validation, derived quantities and real PDF compilation."""

    def setUp(self):
        """Use an isolated copy so invalid fixtures never alter the manual."""
        self.temp = tempfile.TemporaryDirectory(dir=build.ROOT.parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "assembly"
        shutil.copytree(build.ROOT, self.root,
                        ignore=shutil.ignore_patterns("dist", ".build", ".venv", "__pycache__"))

        # Synthetic 1×1 PNG fixtures only; never distributed as manual artwork.
        png = one_pixel_png()
        for step in yaml.safe_load((self.root / "data/steps.yaml").read_text())["steps"]:
            paths = list(step.get("images", []))
            if "warning_image" in step:
                paths.append(step["warning_image"])
            for path in paths:
                image = self.root / path
                image.parent.mkdir(parents=True, exist_ok=True)
                image.write_bytes(png)

    def change_yaml(self, name, modify):
        """Alter a test fixture only."""
        path = self.root / name
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        modify(data)
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

    def test_valid_sources(self):
        """Both complete locales validate."""
        _, _, steps, locales = build.collect(self.root)
        self.assertEqual(list(locales), ["en", "de"])
        self.assertEqual(len(steps), 53)
        self.assertEqual([steps[0]["id"], steps[-1]["id"]], ["01.1", "09.4"])

    def test_important_notices_and_drive_opening(self):
        _, parts, steps, locales = build.collect(self.root)
        self.assertEqual(parts["optical_drive"]["specification"], "Panasonic UJ265 · Slot-In")
        drive = next(st for st in steps if st["id"] == "03.4")
        self.assertEqual(drive["variants"], ["printed", "metal"])
        for lang in locales:
            self.assertIn("Panasonic UJ265", drive["warning_before"][lang])
            path = self.root / "locales" / lang / "important-notices.md"
            text = path.read_text(encoding="utf-8")
            self.assertIn("Panasonic UJ265", text)
            self.assertIn("/assets/steps/09.2/view-02.png", text)
            self.assertIn("07.4", text)
            source = build.source_for(lang, steps, self.root)
            self.assertLess(source.index("s.important_notices"), source.index("#checklist-page"))
        (self.root / "locales/de/important-notices.md").unlink()
        with self.assertRaisesRegex(build.ValidationError, "Missing or empty translation"):
            build.collect(self.root)

    def test_invalid_repository_link(self):
        """Project URLs must be valid HTTPS links."""
        self.change_yaml("manual.yaml", lambda d: d.update(repository="not-a-url"))
        with self.assertRaisesRegex(build.ValidationError, "Invalid HTTPS URL|invalid HTTPS URL"):
            build.collect(self.root)

    def test_missing_cover_author_label(self):
        """All locales must have the author label."""
        self.change_yaml("locales/de/strings.yaml", lambda d: d.pop("author_label"))
        with self.assertRaisesRegex(build.ValidationError, "Missing string"):
            build.collect(self.root)

    def test_missing_translation(self):
        """Missing localized Markdown is rejected."""
        (self.root / "locales/de/step-02.1.md").unlink()
        with self.assertRaisesRegex(build.ValidationError, "Missing or empty translation"):
            build.collect(self.root)

    def test_missing_image(self):
        """Missing CAD illustration is rejected."""
        (self.root / "assets/steps/01.1/view-01.png").unlink()
        with self.assertRaisesRegex(build.ValidationError, "Missing or unsafe asset"):
            build.collect(self.root)

    def test_unknown_part(self):
        """A step may not reference an undefined part."""
        self.change_yaml("data/steps.yaml", lambda d: d["steps"][8]["parts"][0].update(id="unknown"))
        with self.assertRaisesRegex(build.ValidationError, "Unknown part"):
            build.collect(self.root)

    def test_invalid_quantity(self):
        """A non-positive quantity is rejected."""
        self.change_yaml("data/steps.yaml", lambda d: d["steps"][8]["parts"][0].update(qty=0))
        with self.assertRaisesRegex(build.ValidationError, "Invalid quantity"):
            build.collect(self.root)

    def test_missing_part_name(self):
        """Every part needs a name for each configured locale."""
        self.change_yaml("data/parts.yaml", lambda d: d["parts"]["display"]["name"].pop("de"))
        with self.assertRaisesRegex(build.ValidationError, "Missing part translation"):
            build.collect(self.root)

    def test_totals(self):
        """Quantities sum across steps and unknowns propagate."""
        result = build.totals([
            {"parts": [{"id": "known", "qty": 4}, {"id": "unknown", "qty": 2}]},
            {"parts": [{"id": "known", "qty": 2}, {"id": "unknown", "qty": None}]},
        ])
        self.assertEqual(result, [{"id": "known", "qty": 6}, {"id": "unknown", "qty": None}])

    def test_duplicate_step(self):
        """Duplicate step identifiers are rejected."""
        self.change_yaml("data/steps.yaml", lambda d: d["steps"][1].update(id="01.1"))
        with self.assertRaisesRegex(build.ValidationError, "Duplicate step IDs"):
            build.collect(self.root)

    def test_unknown_checklist_part(self):
        self.change_yaml("data/checklists.yaml", lambda d: d["checklists"][0]["groups"][0]["entries"][0].update(id="unknown"))
        with self.assertRaisesRegex(build.ValidationError, "Unknown checklist part"):
            build.collect(self.root)

    def test_invalid_checklist_quantity(self):
        self.change_yaml("data/checklists.yaml", lambda d: d["checklists"][0]["groups"][0]["entries"][0].update(qty=0))
        with self.assertRaisesRegex(build.ValidationError, "Invalid checklist quantity"):
            build.collect(self.root)

    def test_unknown_step_variant(self):
        self.change_yaml("data/steps.yaml", lambda d: d["steps"][0].update(variants=["invalid"]))
        with self.assertRaisesRegex(build.ValidationError, "Invalid step variants"):
            build.collect(self.root)

    def test_missing_checklist_translation(self):
        self.change_yaml("locales/de/checklists.yaml", lambda d: d["title"].pop("purchase"))
        with self.assertRaisesRegex(build.ValidationError, "Missing checklist translation"):
            build.collect(self.root)

    def test_enclosure_branches(self):
        manual, _, steps, _ = build.collect(self.root)
        fabrication = next(c for c in manual["checklists"] if c["id"] == "fabrication")
        groups = {g.get("variant"): {e["id"] for e in g["entries"]} for g in fabrication["groups"]}
        self.assertEqual(groups["printed"], {"case_cover", "front_panel", "back_panel", "side_left", "side_right", "controller_bracket", "push_buttons", "filter_meshes"})
        self.assertEqual(groups["metal"], {"sheet_metal", "shim", "controller_bracket_metal", "push_buttons"})
        self.assertFalse(groups[None] & (groups["printed"] | groups["metal"]))
        self.assertEqual({step["id"] for step in steps if step["variants"] == ["printed"]},
                         {"01.7", *[f"05.{i}" for i in range(1,7)], "08.1", "08.4", "08.5", "08.6", "08.7", *[f"09.{i}" for i in range(1,5)]})
        self.assertEqual([step["id"] for step in steps if step["variants"] == ["metal"]],
                         [f"05B.{i}" for i in range(1, 7)])

    def test_sheet_metal_rear_assembly(self):
        manual, _, steps, _ = build.collect(self.root)
        rear = [step for step in steps if step["chapter"] == "05B"]
        self.assertEqual([step["id"] for step in rear], [f"05B.{i}" for i in range(1, 7)])
        self.assertEqual([step["first"] for step in rear], [True] + [False] * 5)
        self.assertTrue(all(step["variants"] == ["metal"] and step["image_status"] == "approved_drawing"
                            for step in rear))
        self.assertEqual([len(step["images"]) for step in rear], [2, 2, 2, 2, 2, 1])
        self.assertEqual([step["source_page"] for step in rear], list(range(1, 7)))
        for step in rear:
            self.assertEqual(step["images"],
                             [f"assets/steps/{step['id']}/view-{i:02}.png"
                              for i in range(1, len(step["images"]) + 1)])
        self.assertEqual([step["parts"] for step in rear],
                         [[], [{"id": "fan_screws", "qty": 4}],
                          [{"id": "countersunk_m3x8", "qty": 2}],
                          [{"id": "dc_nut", "qty": 1}, {"id": "dc_washer", "qty": 1}],
                          [{"id": "spade", "qty": 2}], []])
        items = {(g.get("variant"), e["id"]): e["qty"]
                 for c in manual["checklists"] for g in c["groups"] for e in g["entries"]}
        for part, qty in (("fan_screws", 4), ("countersunk_m3x8", 2),
                          ("dc_nut", 1), ("dc_washer", 1), ("spade", 2)):
            self.assertEqual(items["metal", part], qty)
        self.assertIsNone(items["metal", "case_fasteners"])
        self.assertIsNone(items["metal", "shim_fasteners"])
        self.assertIn("5 V DC", rear[1]["subtitle"]["en"])

    def test_variant_dust_filters(self):
        manual, parts, steps, _ = build.collect(self.root)
        lists = {c["id"]: {(g.get("variant"), e["id"]): e["qty"]
                           for g in c["groups"] for e in g["entries"]}
                 for c in manual["checklists"]}
        for checklist, part, variant, qty in (
            ("fabrication", "filter_meshes", "printed", 2),
            ("purchase", "pvc_dust_mesh", "metal", 1),
        ):
            entries = lists[checklist]
            self.assertEqual({(v, p): q for (v, p), q in entries.items() if p == part},
                             {(variant, part): qty})
        self.assertNotIn("pvc_dust_mesh", {p for _, p in lists["fabrication"]})
        self.assertNotIn("filter_meshes", {p for _, p in lists["purchase"]})
        self.assertEqual(parts["pvc_dust_mesh"]["specification"], "≈ 10 × 20 cm")
        self.assertEqual(parts["pvc_dust_mesh"]["evidence"], "maintainer")
        self.assertEqual(next(st for st in steps if st["id"] == "08.4")["variants"], ["printed"])

    def test_variant_controller_brackets(self):
        manual, parts, _, _ = build.collect(self.root)
        fabrication = next(c for c in manual["checklists"] if c["id"] == "fabrication")
        items = {(g.get("variant"), e["id"]): e for g in fabrication["groups"]
                 for e in g["entries"]}
        self.assertNotIn((None, "controller_bracket"), items)
        self.assertEqual(items["printed", "controller_bracket"]["qty"], 1)
        metal = items["metal", "controller_bracket_metal"]
        self.assertEqual(metal["qty"], 1)
        self.assertEqual(metal["status"], "pending")
        self.assertNotIn("file", parts["controller_bracket_metal"])
        self.assertEqual(parts["controller_bracket_metal"]["evidence"], "pending")

    def test_minimum_quantity_from_step(self):
        def change(d):
            next(st for st in d["steps"] if st["id"]=="03.1")["parts"][0]["qty"] = 7
        self.change_yaml("data/steps.yaml", change)
        manual, _, _, _ = build.collect(self.root)
        items = [e for c in manual["checklists"] for g in c["groups"] for e in g["entries"]
                 if e.get("from_scope")=="shared" and e["id"]=="screw_m3x8"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["qty"], 39)
        self.assertTrue(items[0]["minimum"])

    def test_raspberry_pi_installation(self):
        manual, parts, steps, _ = build.collect(self.root)
        first, second = [step for step in steps if step["chapter"] == "06"]
        self.assertEqual([first["id"], second["id"]], ["06.1", "06.2"])
        self.assertTrue(first["first"])
        self.assertFalse(second["first"])
        for step in (first, second):
            self.assertEqual(step["variants"], ["printed", "metal"])
            self.assertEqual(len(step["images"]), 2)
        self.assertEqual(first["parts"], [{"id": "screw_m3x8", "qty": 2}])
        self.assertEqual(second["parts"], [])
        items = [e for c in manual["checklists"] for g in c["groups"] for e in g["entries"]
                 if e.get("from_scope") == "shared" and e["id"] == "screw_m3x8"]
        self.assertEqual([e["qty"] for e in items], [38])
        shim = next(e for c in manual["checklists"] for g in c["groups"] for e in g["entries"]
                    if e["id"] == "shim")
        self.assertEqual(parts["shim"]["file"], "Case Shim (Sheet Metal Casing).sc")
        self.assertNotEqual(shim.get("status"), "pending")
        for lang in ("de", "en"):
            body = build.convert_markdown(self.root / "locales" / lang / "step-01.2.md", self.root)
            self.assertNotIn("No additional text", body)
            self.assertNotIn("<!--", body)

    def test_usb_assembly(self):
        manual, _, steps, _ = build.collect(self.root)
        usb = [step for step in steps if step["chapter"] == "07"]
        self.assertEqual([step["id"] for step in usb], [f"07.{i}" for i in range(1, 7)])
        self.assertEqual([step["first"] for step in usb], [True] + [False] * 5)
        self.assertEqual([len(step["images"]) for step in usb], [2, 2, 2, 2, 2, 2])
        self.assertTrue(all(step["variants"] == ["printed", "metal"] for step in usb))
        self.assertEqual([step["parts"] for step in usb],
                         [[], [], [{"id": "screw_m3x8", "qty": 2}], [], [],
                          [{"id": "screw_m3x8", "qty": 4}]])
        items = [e for c in manual["checklists"] for g in c["groups"] for e in g["entries"]
                 if e.get("from_scope") == "shared" and e["id"] == "screw_m3x8"]
        self.assertEqual([e["qty"] for e in items], [38])

    def test_base_square_nuts(self):
        manual, parts, steps, locales = build.collect(self.root)
        base_step = next(st for st in steps if st["id"] == "01.9")
        self.assertEqual([st["id"] for st in steps if st["chapter"] == "01"],
                         [f"01.{i}" for i in range(1, 10)])
        self.assertEqual(base_step["variants"], ["printed", "metal"])
        self.assertEqual(base_step["parts"], [{"id": "nut_m3_square", "qty": 4}])
        self.assertEqual(parts["nut_m3_square"]["specification"], "M3 · DIN 562")
        self.assertEqual(base_step["images"], ["assets/steps/01.9/view-01.png",
                                               "assets/steps/01.9/view-02.png"])
        self.assertEqual(next(st for st in steps if st["id"] == "02.4")["parts"][-1],
                         {"id": "nut_m3", "qty": 4})
        for lang in locales:
            body = (self.root / "locales" / lang / "step-08.5.md").read_text(encoding="utf-8")
            self.assertIn("01.9", body)

    def test_enclosure_assembly(self):
        manual, _, steps, _ = build.collect(self.root)
        assembly = [step for step in steps if step["chapter"] == "08"]
        self.assertEqual([step["id"] for step in assembly], [f"08.{i}" for i in range(1, 8)])
        self.assertEqual([step["first"] for step in assembly], [True] + [False] * 6)
        self.assertEqual([len(step["images"]) for step in assembly], [2, 2, 2, 2, 2, 3, 2])
        self.assertEqual(assembly[5]["images"][-1], "assets/steps/08.6/view-03.png")
        self.assertEqual(assembly[5]["figure_height_mm"], 55)
        self.assertTrue(all(len(assembly[5]["captions"][lang]) == 3 for lang in ("en", "de")))
        self.assertEqual(assembly[2]["parts"], [{"id": "screw_m3x8", "qty": 10}])
        self.assertEqual(assembly[4]["parts"], [{"id": "button_head_m3x8", "qty": 4}])
        items = {(g.get("variant"), e["id"]): e["qty"]
                 for c in manual["checklists"] for g in c["groups"] for e in g["entries"]}
        self.assertEqual(items[None, "screw_m3x8"], 38)
        self.assertEqual(items[None, "nut_m3"], 4)
        self.assertNotIn(("printed", "nut_m3"), items)
        self.assertEqual(items[None, "nut_m3_square"], 4)
        self.assertNotIn(("printed", "nut_m3_square"), items)
        self.assertNotIn(("metal", "nut_m3_square"), items)
        self.assertEqual(items["printed", "button_head_m3x8"], 16)
        self.assertEqual(items["printed", "screw_m3x8"], 2)
        self.assertEqual(assembly[5]["parts"], [{"id": "screw_m3x8", "qty": 2}])
        self.assertEqual(assembly[6]["parts"], [{"id": "button_head_m3x8", "qty": 4}])
        self.assertIn(("printed", "super_glue"), items)

    def test_front_and_back_panel_assembly(self):
        manual, _, steps, _ = build.collect(self.root)
        panels = [step for step in steps if step["chapter"] == "09"]
        self.assertEqual([step["id"] for step in panels], [f"09.{i}" for i in range(1, 5)])
        self.assertEqual([step["first"] for step in panels], [True, False, False, False])
        self.assertTrue(all(step["variants"] == ["printed"] for step in panels))
        self.assertTrue(all(len(step["images"]) == 2 for step in panels))
        self.assertEqual([step["parts"] for step in panels],
                         [[{"id": "push_buttons", "qty": 9}],
                          [{"id": "button_head_m3x8", "qty": 4}], [],
                          [{"id": "button_head_m3x8", "qty": 4}]])
        items = {(g.get("variant"), e["id"]): e["qty"]
                 for c in manual["checklists"] for g in c["groups"] for e in g["entries"]}
        self.assertEqual(items["printed", "push_buttons"], 9)
        self.assertIsNone(items["metal", "push_buttons"])
        self.assertNotIn((None, "push_buttons"), items)
        self.assertEqual(items["printed", "button_head_m3x8"], 16)
        self.assertNotIn(("printed", "case_fasteners"), items)
        self.assertIn(("metal", "case_fasteners"), items)

    def test_warning_image_validation(self):
        _, _, steps, _ = build.collect(self.root)
        pi = next(st for st in steps if st["id"] == "06.1")
        path = pi["warning_image"]
        self.assertEqual(path, "assets/steps/06.1/warning-01.png")
        (self.root / path).unlink()
        with self.assertRaisesRegex(build.ValidationError, "Missing or unsafe asset"):
            build.collect(self.root)
        build.collect(self.root, allow_missing_images=True)
        self.change_yaml("data/steps.yaml", lambda d: next(
            st for st in d["steps"] if st["id"] == "06.1").update(warning_image="assets/steps/06.2/warning-01.png"))
        with self.assertRaisesRegex(build.ValidationError, "Invalid warning image path"):
            build.collect(self.root, allow_missing_images=True)

    def test_warning_image_requires_text(self):
        self.change_yaml("data/steps.yaml", lambda d: next(
            st for st in d["steps"] if st["id"] == "06.1").pop("warning_before"))
        with self.assertRaisesRegex(build.ValidationError, "Warning image needs warning text"):
            build.collect(self.root)

    def test_cable_routing_and_fan_clearance(self):
        manual, _, steps, _ = build.collect(self.root)
        by_id = {step["id"]: step for step in steps}
        for identifier in ("07.4", "08.3"):
            self.assertEqual(by_id[identifier]["variants"], ["printed", "metal"])
        self.assertEqual(by_id["07.4"]["images"],
                         ["assets/steps/07.4/view-01.png", "assets/steps/07.4/view-02.png"])
        for lang in ("en", "de"):
            self.assertEqual(len(by_id["07.4"]["captions"][lang]), 2)
        warning = by_id["08.3"]["warning_before"]
        self.assertIn("Lüfterrad", warning["de"])
        self.assertIn("rotor", warning["en"])
        self.assertTrue(all("07.4" in warning[lang] for lang in ("en", "de")))
        # A future illustration can be enabled without changing the template.
        image = "assets/steps/08.3/warning-01.png"
        (self.root / image).write_bytes(one_pixel_png())
        self.change_yaml("data/steps.yaml", lambda d: next(
            st for st in d["steps"] if st["id"] == "08.3").update(warning_image=image))
        build.collect(self.root)
        tools = next(c for c in manual["checklists"] if c["id"] == "tools")
        entries = [(g.get("variant"), e) for g in tools["groups"]
                   for e in g["entries"] if e["id"] == "cable_ties"]
        self.assertEqual(len(entries), 1)
        self.assertIsNone(entries[0][0])
        self.assertIsNone(entries[0][1]["qty"])

    def test_preassembly_warning_translation(self):
        _, _, steps, _ = build.collect(self.root)
        pi = next(st for st in steps if st["id"] == "06.1")
        self.assertTrue(all("microSD" in pi["warning_before"][lang] for lang in ("en", "de")))
        self.change_yaml("data/steps.yaml", lambda d: next(
            st for st in d["steps"] if st["id"] == "06.1")["warning_before"].pop("de"))
        with self.assertRaisesRegex(build.ValidationError, "06.1 warning_before/de"):
            build.collect(self.root)

    def test_insert_counts(self):
        manual, _, steps, _ = build.collect(self.root)
        self.assertFalse(any("coordinates" in st for st in steps))
        items = [e for c in manual["checklists"] for g in c["groups"] for e in g["entries"] if e["id"]=="heat_inserts_m3"]
        self.assertEqual([(e["from_scope"],e["qty"]) for e in items], [("shared",54),("printed",2)])

    def test_overview_details_layout(self):
        _, _, steps, _ = build.collect(self.root)
        self.assertEqual([st["id"] for st in steps if st.get("figure_layout") == "overview_details"],
                         ["04.4"])

    def test_invalid_figure_layout(self):
        for invalid in ("unknown", None, True):
            with self.subTest(layout=invalid):
                self.change_yaml("data/steps.yaml", lambda d: next(
                    st for st in d["steps"] if st["id"] == "04.4").update(figure_layout=invalid))
                with self.assertRaisesRegex(build.ValidationError, "Invalid figure layout"):
                    build.collect(self.root)
        self.change_yaml("data/steps.yaml", lambda d: next(
            st for st in d["steps"] if st["id"] == "04.4").update(
                figure_layout="overview_details", images=["assets/steps/04.4/view-01.png"]))
        with self.assertRaisesRegex(build.ValidationError, "Invalid figure layout"):
            build.collect(self.root)

    def test_invalid_figure_height(self):
        for invalid in (0, 121, "55", True):
            with self.subTest(height=invalid):
                self.change_yaml("data/steps.yaml", lambda d: next(
                    st for st in d["steps"] if st["id"] == "08.6").update(figure_height_mm=invalid))
                with self.assertRaisesRegex(build.ValidationError, "Invalid figure height"):
                    build.collect(self.root)

    def test_image_caption_mismatch(self):
        self.change_yaml("data/steps.yaml", lambda d: d["steps"][0]["images"].pop())
        with self.assertRaisesRegex(build.ValidationError, "Image/caption mismatch"):
            build.collect(self.root)

    def test_asset_link_inside_the_repository_is_accepted(self):
        """assets/logo.svg may link to the logo elsewhere in the repository."""
        logo = self.root / "assets/logo.svg"
        target = self.root.parent / "logo-elsewhere.svg"   # outside assets/, inside the tree
        target.write_bytes(logo.read_bytes())
        logo.unlink()
        logo.symlink_to(target)
        build.collect(self.root)

    def test_asset_link_out_of_the_repository_is_refused(self):
        """A link must not pull a file from outside the repository into the PDF."""
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / "logo.svg"
            target.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
            logo = self.root / "assets/logo.svg"
            logo.unlink()
            logo.symlink_to(target)
            with self.assertRaisesRegex(build.ValidationError, "Missing or unsafe asset"):
                build.collect(self.root)

    def test_asset_path_with_parent_directory_is_refused(self):
        """Asset names may not climb out of assets/."""
        self.change_yaml("manual.yaml", lambda d: d.update(logo="assets/../README.md"))
        with self.assertRaisesRegex(build.ValidationError, "Invalid asset path"):
            build.collect(self.root)

    def test_provenance_needs_no_original_drawing_file(self):
        """Source and page name the original draft; the file itself is not required."""
        self.assertFalse((self.root / "source-drawings").exists())
        build.collect(self.root)
        self.change_yaml("data/steps.yaml", lambda d: d["steps"][0].update(source_page=0))
        with self.assertRaisesRegex(build.ValidationError, "Missing drawing provenance"):
            build.collect(self.root)

    def test_preflight_missing_images(self):
        (self.root / "assets/steps/01.1/view-01.png").unlink()
        build.collect(self.root, allow_missing_images=True)

    def test_pending_step_cannot_have_drawing(self):
        self.change_yaml("data/steps.yaml", lambda d: next(st for st in d["steps"] if st["id"] == "05B.1").update(
            image_status="pending", image="assets/steps/05.1.png"))
        with self.assertRaisesRegex(build.ValidationError, "Pending step cannot"):
            build.collect(self.root)

    def test_variant_specific_counts(self):
        manual, _, _, _ = build.collect(self.root)
        items = [e for c in manual["checklists"] for g in c["groups"] for e in g["entries"]
                 if e["id"]=="countersunk_m3x8"]
        self.assertEqual([e["qty"] for e in items], [4,2,2])

    def test_purchased_wiring_quantities(self):
        manual, parts, _, _ = build.collect(self.root)
        purchase = next(c for c in manual["checklists"] if c["id"] == "purchase")
        entries = {e["id"]: e["qty"] for g in purchase["groups"] for e in g["entries"]}
        expected = {"dc_black_30": 1, "dc_red_30": 1, "dc_red_5": 1,
                    "fan_dupont_wire": 2, "fan_usb_power": 1,
                    "molex_housing": 2, "molex_crimp_terminal": 4,
                    "fan_board": 1, "pi_power_cable": 1, "pi_data_cable": 1,
                    "display_cable": 1}
        self.assertEqual({key: entries[key] for key in expected}, expected)
        self.assertNotIn("hub_wires", entries)
        self.assertNotIn("fan_wiring", entries)
        self.assertNotIn("fan_control_cable", entries)
        self.assertEqual(parts["molex_housing"]["specification"], "Molex 22-01-2027")
        self.assertIn("08650805", parts["molex_crimp_terminal"]["specification"])
        self.assertIn("AWG 16 / 18", parts["dc_black_30"]["specification"])
        self.assertIn("30 cm / 1 ft", parts["dc_red_30"]["specification"])
        self.assertIn("5 cm / 2 in", parts["dc_red_5"]["specification"])

    def test_fan_voltage_and_reference_switch(self):
        _, parts, steps, _ = build.collect(self.root)
        fan = parts["fan"]["specification"]
        self.assertIn("5 V DC", fan)
        self.assertIn("50 × 50 × 10 / 15 mm", fan)
        self.assertNotIn("12 V", fan)
        self.assertIn("12 V", parts["dc_supply"]["specification"])
        self.assertIn("Adam Tech SW-R3-1A-A-1-0", parts["power_switch"]["specification"])
        st = next(s for s in steps if s["id"] == "05.1")
        self.assertIn("5 V DC", st["subtitle"]["en"])
        self.assertNotIn("Gelid", st["subtitle"]["en"])

    def test_integrated_cable_tie_loops(self):
        manual, parts, _, _ = build.collect(self.root)
        fab = next(c for c in manual["checklists"] if c["id"] == "fabrication")
        entries = {e["id"]: e for g in fab["groups"] for e in g["entries"]}
        self.assertNotIn("cable_tie_loop", entries)
        self.assertNotIn("cable_tie_loop", parts)
        self.assertIn("Integrated cable tie loops", entries["base"]["note"]["en"])

    def test_both_pdfs(self):
        """Actually compile both languages using Pandoc and Typst."""
        manual, parts, steps, locales = build.collect(self.root)
        for lang, strings in locales.items():
            with self.subTest(lang=lang):
                pdf = build.build(lang, manual, parts, steps, strings, "test-1", self.root)
                self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
                self.assertGreater(pdf.stat().st_size, 10000)


if __name__ == "__main__":
    unittest.main()
