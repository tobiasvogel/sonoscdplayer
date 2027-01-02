# SonosCDPlayer — multilingual assembly manual (0.6 prototype)

Standalone documentation build for both enclosure variants. The 53 supplied
technical sheets cover steps 01–09 and document the complete mechanical
assembly sequence for variant A. Section 05B.1–05B.6 documents the rear
component mounting sequence for the sheet-metal enclosure.
Variant B, electrical checks and commissioning remain incomplete; this is
not a released assembly or procurement guide.

## Build locally

Requirements: Python 3.11+ (tested with 3.12), Pandoc 3.1.11.1+ with Typst writer,
DejaVu Sans fonts, and the pinned Python dependencies. Typst 0.14.2 is provided
by the Python package; no separate Typst CLI is required.

From `docs/assembly`:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python build.py --check
python build.py --all
python build.py --lang de
python -m unittest discover -s tests -v
```

On Windows PowerShell use `.venv\Scripts\Activate.ps1`. Once installed, builds
require no internet access. Generated PDFs appear in `dist/` and temporary
Typst/JSON sources in `.build/`.

## Build on GitHub

The workflow *assembly manual* (`.github/workflows/assembly-manual.yml`) runs
on demand: Actions › *assembly manual* › *Run workflow*, optionally with the
version to print. It installs Pandoc 3.1.11.1 and the pinned Python packages,
runs `build.py --check`, the build tests and `build.py --all`, and attaches the
PDFs to the run as the artifact `assembly-manual-<run number>` (kept 30 days).

## Source structure

- `manual.yaml`: document metadata and languages.
- `data/steps.yaml`: ordered chapter/sheet IDs, bilingual sheet subtitles,
  captions, source PDF/page/revision, image pointers,
  newly used fasteners and variant applicability.
  Optional `figure_layout: overview_details` places three views in a large
  overview above two side-by-side details (currently step 04.4).
- `data/parts.yaml`: shared component catalogue and specifications.
- `data/checklists.yaml`: checklist categories, groups, quantities and
  translation notes. `from_scope: shared|printed|metal` calculates minimum
  quantities from sheets applicable to the given scope. Shared means a step
  assigned to both variants; printed/metal mean exclusive steps. Counts are
  incremental, not totals of all components already assembled.
- `data/variants.yaml`: enclosure descriptions.
- `locales/{en,de}/important-notices.md`: pre-purchase and pre-assembly warnings; reuses the front-panel view from step 09.2.
- `locales/{en,de}/step-XX.Y.md`: editable localized assembly instructions
  and notices; `strings.yaml` contains sheet titles and UI labels.
- `assets/steps/`: individual PNGs, one directory per sheet; paths and captions are defined in `data/steps.yaml`.
- `source` and `source_page` in `data/steps.yaml`: the original German draft
  each sheet comes from, for traceability; the drafts themselves are not in
  the repository.
- `assets/`: images of the manual. An entry may be a symbolic link to a file
  elsewhere in the repository (`assets/logo.svg` links to `docs/logo_new.svg`),
  never to one outside it.
- `templates/manual.typ`: common portrait preparation and portrait technical
  sheet layout. `templates/callouts.lua`: Pandoc note/warning/check conversion.
- `tests/test_build.py`: regression tests, including real builds.
- `dist/`: generated bilingual PDFs (not versioned).

## Image handover

Render each new view separately, without page titles or captions, preferably
2400 pixels wide or more, on white or transparent background.
Keep insertion IDs, arrows and Pin 1 markings. Use language-neutral graphics;
for 03.3 use hole markers and for 04.5 use the pinout diagram (signal names unchanged).
The step data specifies every path and caption, including the three views for 04.4.
For step 01.9, supply `01.9/view-01.png` (four pockets) and
`01.9/view-02.png` (rear right insertion detail). Replace the base views
in 01.1 and the lower side-panel fastening views in 08.5 for the revised base.
For variant B, supply `05B.1/view-01.png` and `view-02.png` through
`05B.5/view-01.png` and `view-02.png`, and only `05B.6/view-01.png`,
in their respective directories under `assets/steps/`. Keep the printed
back-panel images in 05.1–05.6 separate.
For step 06, provide `06.1/view-01.png` (assembly), `06.1/view-02.png` (I07/I08),
`06.2/view-01.png` (connection) and `06.2/view-02.png` (pin 1 alignment) under
`assets/steps/`. Retain the I07/I08 and pin 1 markers. Also provide
`assets/steps/06.1/warning-01.png` for the microSD warning.
For step 07, supply two views (`view-01.png` and `view-02.png`) in each
directory `07.1/` through `07.6/` under `assets/steps/`. In `07.4/`,
the first view shows the cable routing without a cable tie, and the second
shows an example with a cable tie at an integrated loop. Preserve the
numbered connector labels 1–4 in 07.5.
For step 08, supply two views (`view-01.png` and `view-02.png`) in each of
`08.1/` through `08.7/`, under `assets/steps/`. For 08.6 also supply
`view-03.png` (preassembled cover and frame, top of cover facing down).
For step 09, supply two views (`view-01.png` and `view-02.png`) in each of
`09.1/` through `09.4/`, under `assets/steps/`. Preserve the button symbols
and corner fastening markers.
Run `python build.py --check --allow-missing-images` before adding PNGs;
then run the normal strict check and both builds. Missing PNGs prevent PDF builds.
The original drafts are named for provenance only, not embedded in the new manual.

## Authoring workflow

1. Add a new sheet with a stable ID such as `06.1`, its chapter, title in both
   locale dictionaries, subtitle, captions, newly consumed fasteners,
   source metadata and figure(s). Create both Markdown instruction files.
   Optional `figure_height_mm` (integer 1–120) overrides the default maximum
   height of each figure on that sheet. Verify both languages still fit on
   one page; 08.6 uses 55 mm for its three views.
2. Set `first: true` for the first sheet of a chapter. The contents lists
   chapter headings. Keep the existing original step numbers unchanged.
3. Set `variants: [printed, metal]` for common work,
   `variants: [printed]` for A only, `variants: [metal]` for B only.
   Sheet 01.7 (case cover) and all six sheets in chapter 05 apply only to A.
   Sheets 08.1, 08.4–08.7 and all of chapter 09 also apply only to A.
   All six sheets in chapter 05B apply only to B. Later enclosure assembly for B remains incomplete.
4. Mark incomplete drawings with `image_status: pending` and no image or
   quantities; explain the outstanding work in Markdown. Do not reuse A
   drawings for B.
5. Use `qty: null` for unresolved quantities. A derived minimum count uses
   `from_scope` and sums only the matching steps. Distinct shared and
   variant-specific checklist groups must not be added together across both
   variants. The table is not yet a complete BOM.
6. For warnings that must be seen before any assembly action, add the optional
   bilingual `warning_before` mapping to the sheet data. It renders an amber
   notice above the figures (see 06.1, 08.3 and 08.5). Optionally set
   `warning_image` to a PNG in that sheet's asset directory, such as
   `assets/steps/06.1/warning-01.png`. The image appears to the right of the
   warning text and is shared by both languages.
   Other notes use Markdown fenced divs, for example:

```markdown
::: warning
Do not proceed until the drawing is approved.
:::
```

7. Run validation and both builds. Verify page count, outline, sheet IDs,
   image legibility, and all new content in both languages.

## Integration

Copy this self-contained directory into the project's existing `docs/`
directory after review. Do not overwrite the existing top-level BOM or runtime
dependencies.
Source PDF drawings and derived figures retain the original project attribution.
