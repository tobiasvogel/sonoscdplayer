// Shared A4 layout — all languages use this file.
#let ink = rgb("#192a37")
#let muted = rgb("#526676")
#let accent = rgb("#175e78")
#let pale = rgb("#eef4f6")
#let rule = rgb("#cbd7df")
#let amber = rgb("#94531b")
#let gold = rgb("#fff3e6")

#let label(body) = text(size: 9pt, weight: "bold", fill: accent, tracking: 0.7pt, body)
#let small(body) = text(size: 9pt, fill: muted, body)
#let hline() = line(length: 100%, stroke: 0.65pt + rule)

#let notice-box(s, kind, body, illustration: none) = block(
  width: 100%, fill: if kind == "warning" { gold } else { pale },
  stroke: (left: 2.5pt + if kind == "warning" { amber } else { accent }),
  inset: (x: 12pt, y: 9pt), radius: 2pt, breakable: true,
)[
  #let message = [
    #text(size: 9pt, weight: "bold", fill: if kind == "warning" { amber } else { accent }, s.at(kind))
    #v(2pt)
    #body
  ]
  #if illustration == none { message } else {
    grid(columns: (1fr, 36mm), gutter: 8pt, align: (left + horizon, center + horizon),
      message,
      image("/" + illustration, width: 100%, height: 24mm, fit: "contain"),
    )
  }
]

#let setup(d, s, body) = {
  set document(title: d.project + " — " + s.title, author: d.author)
  set text(font: "DejaVu Sans", size: 11pt, fill: ink, lang: d.lang)
  set par(leading: 0.65em, spacing: 0.75em)
  set page(
    paper: "a4",
    margin: (top: 25mm, bottom: 22mm, left: 17mm, right: 17mm),
    header: context {
      if counter(page).get().first() > 1 {
        grid(columns: (1fr, auto), align: (left, right),
          [#text(weight: "bold", size: 10pt)[#d.project] #h(7pt) #small(s.title)],
          small(d.version + "  /  " + upper(d.lang)),
        )
        v(4pt)
        hline()
      }
    },
    footer: context {
      if counter(page).get().first() > 1 {
        hline()
        v(4pt)
        grid(columns: (1fr, auto), align: (left, right),
          text(size: 8pt, fill: muted, s.draft),
          text(size: 9pt, fill: ink, counter(page).display("1 / 1", both: true)),
        )
      }
    },
  )
  show heading.where(level: 1): it => block(above: 0pt, below: 13pt)[
    #text(size: 25pt, weight: "bold", fill: ink, it.body)
  ]
  show heading.where(level: 2): it => block(above: 10pt, below: 5pt)[
    #text(size: 13pt, weight: "bold", fill: accent, it.body)
  ]
  set list(spacing: 5pt)
  set enum(spacing: 6pt)
  body
}

#let cover(d, s) = {
  grid(columns: (auto, 1fr), gutter: 9pt, align: horizon,
    image("/" + d.logo, width: 16mm),
    text(size: 17pt, weight: "bold", d.project),
  )
  v(20mm)
  label(s.draft)
  v(6pt)
  text(size: 39pt, weight: "bold", fill: ink, s.title)
  v(6pt)
  text(size: 13pt, fill: muted, s.cover_subtitle)
  v(12mm)
  block(width: 100%, fill: pale, radius: 3pt, clip: true,
    image("/" + d.cover, width: 100%, fit: "contain"))
  v(5pt)
  small(s.cover_caption)
  v(1fr)
  hline()
  v(6pt)
  grid(columns: (1fr, 1.45fr), gutter: 12pt, align: top,
    [
      #label(s.author_label)
      #v(2pt)
      #text(weight: "bold", size: 13pt, d.author)
    ],
    [
      #grid(columns: (auto, 1fr), gutter: 6pt, row-gutter: 6pt,
        text(size: 9pt, weight: "bold", fill: muted, s.website_label),
        link(d.website, text(size: 10pt, fill: accent, d.website.replace("https://", ""))),
        text(size: 9pt, weight: "bold", fill: muted, s.repository_label),
        link(d.repository, text(size: 10pt, fill: accent, d.repository.replace("https://", ""))),
      )
    ],
  )
  v(9pt)
  hline()
  v(6pt)
  grid(columns: (1fr, auto), [#text(weight: "bold")[#s.language] #h(8pt) #small(upper(d.lang))], small(d.version))
}

#let part-table(d, s, items, full: false) = {
  let cells = items.map(item => {
    let p = d.parts.at(item.id)
    let qty = if item.qty == none { s.unknown } else { str(item.qty) }
    let spec = if p.specification == "" { "—" } else { p.specification }
    if full { (p.name.at(d.lang), spec, qty, s.at(p.evidence)) }
    else { (p.name.at(d.lang), spec, qty) }
  }).flatten()
  let headers = if full { (s.part, s.specification, s.quantity, s.evidence) } else { (s.part, s.specification, s.quantity) }
  table(
    columns: if full { (1.6fr, 1.3fr, 0.55fr, 1fr) } else { (1.5fr, 1.2fr, 0.5fr) },
    align: if full { (left, left, right, left) } else { (left, left, right) },
    inset: (x: 8pt, y: 9pt),
    stroke: (x: none, y: 0.5pt + rule),
    fill: (x, y) => if y == 0 { accent } else if calc.odd(y) { pale } else { white },
    table.header(..headers.map(h => text(fill: white, weight: "bold", size: 10pt, h))),
    ..cells.map(c => text(size: 10pt, c)),
  )
}

#let step-page(d, s, step, body) = {
  grid(columns: (1fr, auto), align: (left, right),
    label(s.step + " " + step.id),
    text(size: 8.5pt, weight: "bold", fill: accent,
      if step.variants.len() == d.variants.len() { s.checklists.part_all + " · A + B" }
      else { step.variants.map(key => d.variants.at(key).code + " · " + d.variants.at(key).name.at(d.lang)).join(" / ") }),
  )
  v(2pt)
  heading(level: 1, s.step_titles.at(step.id))
  block(width: 100%, fill: pale, radius: 3pt, clip: true,
    image("/" + step.image, width: 100%, fit: "contain"))
  v(3pt)
  small(s.at(step.image_status))
  v(11pt)
  text(size: 13pt, weight: "bold", fill: accent, s.required)
  v(3pt)
  part-table(d, s, step.parts)
  v(7pt)
  body
}

// Checklist colors are desaturated for legibility on paper.
#let checklist-colors = (
  purchase: rgb("#216b79"),
  fasteners: rgb("#84632e"),
  fabrication: rgb("#526b4e"),
  tools: rgb("#675885"),
)
#let tickbox(color) = box(width: 4mm, height: 4mm, stroke: 0.85pt + color, radius: 0.5pt)
#let group-title(d, c, group, color, tool-list: false) = {
  let variant = group.at("variant", default: none)
  let heading-text = if variant == none { group.title.at(d.lang) }
    else { d.variants.at(variant).code + "  ·  " + group.title.at(d.lang) }
  block(width: 100%, fill: color.lighten(88%), inset: (x: 7pt, y: 4pt), radius: 2pt)[
    #grid(columns: (1fr, auto), align: (left, right),
      text(size: 10pt, weight: "bold", fill: color, heading-text),
      if not tool-list { text(size: 8.5pt, weight: "bold", fill: color, c.quantity) },
    )
  ]
}
#let checklist-table(d, c, group, color, tool-list: false, quantity-width: 47pt, compact: false, row-padding: none) = {
  let rows = group.entries.map(item => {
    let p = d.parts.at(item.id)
    let status = item.at("status", default: none)
    let detail = (
      if p.specification != "" { p.specification },
      if "file" in p { 
        if item.id == "sheet_metal" { "PDF / DXF" } else { p.file }
      },
      if "note" in item { item.note.at(d.lang) },
      if status == "optional" or status == "pending" { c.at(status) },
    ).filter(x => x != none).join(" · ")
    let amount = if item.qty == none { c.unknown }
      else if item.at("minimum", default: false) { c.minimum + " " + str(item.qty) }
      else { str(item.qty) }
    let item-fill = if status == "pending" { muted } else { ink }
    let part-name = text(size: if compact { 9.5pt } else { 10pt }, weight: "medium", fill: item-fill, p.name.at(d.lang))
    let detail-text = text(size: if compact { 8.8pt } else { 9.2pt }, fill: muted, detail)
    if tool-list {
      (tickbox(color), part-name, detail-text)
    } else {
      (tickbox(color), part-name, detail-text, text(size: 9pt, fill: if item.qty == none { muted } else { ink }, amount))
    }
  }).flatten()
  table(
    columns: if tool-list { (18pt, 1.35fr, 1fr) } else { (18pt, 1.05fr, 1.4fr, quantity-width) },
    align: if tool-list { (center + horizon, left + horizon, left + horizon) }
      else { (center + horizon, left + horizon, left + horizon, right + horizon) },
    inset: (x: 5pt, y: if row-padding != none { row-padding } else if compact { 3pt } else { 4.5pt }),
    stroke: (x: none, y: 0.35pt + rule),
    ..rows,
  )
}
#let variant-selection(d, c, color) = {
  grid(columns: (1fr, 1fr), gutter: 8pt,
    ..("printed", "metal").map(key => {
      let option = d.variants.at(key)
      block(width: 100%, fill: color.lighten(91%), stroke: 0.4pt + color.lighten(40%), radius: 3pt, inset: 7pt, breakable: false)[
        #grid(columns: (auto, 1fr), gutter: 6pt, align: top,
          tickbox(color),
          [#text(size: 9.5pt, weight: "bold", fill: color, option.code + "  ·  " + option.name.at(d.lang))
           #v(2pt)
           #text(size: 8.4pt, fill: muted, option.description.at(d.lang))],
        )
      ]
    })
  )
}
#let checklist-page(d, s, page-data) = {
  let c = s.checklists
  let id = page-data.id
  let color = checklist-colors.at(id)
  let tool-list = id == "tools"
  block(width: 100%, height: 3pt, fill: color, radius: 1pt)
  v(5pt)
  heading(level: 1, text(fill: color, c.title.at(id)))
  text(size: 10pt, fill: muted, c.subtitle.at(id))
  v(6pt)
  if id == "fabrication" {
    text(size: 9pt, fill: color, weight: "bold", c.choose)
    v(3pt)
    variant-selection(d, c, color)
    v(5pt)
  }
  for group in page-data.groups {
    group-title(d, c, group, color, tool-list: tool-list)
    checklist-table(d, c, group, color, tool-list: tool-list, quantity-width: if id == "fasteners" { 56pt } else { 47pt }, compact: id in ("purchase", "fabrication", "fasteners"), row-padding: if id == "purchase" { 2.3pt } else { none })
    v(2pt)
  }
  v(4pt)
  block(width: 100%, stroke: (left: 2pt + color), fill: color.lighten(92%), inset: 8pt, radius: 2pt)[
    #text(size: 8.8pt, fill: muted, c.note.at(id))
  ]
}

// Portrait technical sheets with independent figures.
#let technical-sheet(d, s, step, body) = {
  set text(size: 11pt)
  set par(spacing: 4pt, leading: 0.52em)
  show heading.where(level: 1): it => block(above: 0pt, below: 2pt)[
    #text(size: 12pt, weight: "bold", fill: accent, it.body)
  ]
  let branch = if step.variants.len() == 2 { s.checklists.part_all + " · A + B" } else { step.variants.map(k => d.variants.at(k).code + " · " + d.variants.at(k).name.at(d.lang)).join(" / ") }
  grid(columns: (1fr, auto), align: (left, right),
    if step.first { heading(level: 1, step.chapter + " · " + d.chapters.at(step.chapter).at(d.lang)) }
    else { label(step.chapter + " · " + d.chapters.at(step.chapter).at(d.lang)) },
    block(fill: if step.variants.len() == 2 { pale } else { rgb("#e8eee5") }, inset: (x: 8pt,y: 4pt), radius: 2pt, text(size: 9pt, weight: "bold", fill: accent, branch)),
  )
  v(3pt)
  text(size: 20pt, weight: "bold", step.id + "  " + s.step_titles.at(step.id))
  v(2pt)
  text(size: 10pt, fill: muted, step.subtitle.at(d.lang))
  v(4pt)
  hline()
  if "warning_before" in step {
    v(4pt)
    notice-box(s, "warning", step.warning_before.at(d.lang), illustration: step.at("warning_image", default: none))
    v(4pt)
  }
  if step.image_status == "pending" {
    v(8pt)
    block(width: 100%, inset: 15pt, fill: pale, radius: 3pt)[
      #text(size: 14pt, weight: "bold", fill: accent, s.pending_sheet)
    ]
    v(12pt)
    body
  } else {
    let caps = step.captions.at(d.lang)
    let default-height = if caps.len() == 1 { 120 } else if caps.len() == 2 { 66 } else { 43 }
    let figure-height = step.at("figure_height_mm", default: default-height) * 1mm
    let view(i, height) = block(width: 100%, breakable: false)[
      #text(size: 9pt, weight: "bold", fill: accent, caps.at(i))
      #v(2pt)
      #align(center, image("/" + step.images.at(i), width: 100%, height: height, fit: "contain"))
    ]
    if step.at("figure_layout", default: "stacked") == "overview_details" {
      view(0, 100mm)
      v(3pt)
      grid(columns: (1fr, 1fr), column-gutter: 6mm,
        view(1, 47mm),
        view(2, 47mm),
      )
      v(3pt)
    } else {
      for i in range(step.images.len()) {
        view(i, figure-height)
        v(3pt)
      }
    }
    body
    if step.chapter == "01" and step.parts.any(p => p.id == "heat_inserts_m3") {
      text(size: 8pt, fill: muted, s.insert_legend)
    }
    v(1fr)
    grid(columns: (1fr, auto), align: (left, right), text(size: 8pt, fill: muted, s.source_revision + " · " + step.source_revision),
      text(size: 8pt, fill: muted, if step.chapter == "05" { s.skip_a } else { "" }))
  }
}
