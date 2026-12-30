-- Translate Markdown fenced divs to the shared Typst notice component.
function Div(el)
  local kind = el.classes[1]
  if kind == "note" or kind == "warning" or kind == "check" then
    local body = pandoc.write(pandoc.Pandoc(el.content), "typst")
    return pandoc.RawBlock("typst", '#notice("' .. kind .. '")[\n' .. body .. '\n]')
  end
end
