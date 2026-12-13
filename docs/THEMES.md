# Display themes

A theme sets the colors of the display screens. It is a small TOML file
that names a color for each role, such as the background, the main text or
the selected menu row. The layout and the icons stay the same.

Color displays (SSD1351, ST7735S) show the colors. The grayscale SSD1327
shows only their brightness in 16 steps, so two different colors of the
same brightness look the same there.

## Choosing a theme

Set the name under `[ui]` in `/etc/sonoscdplayer/ui.toml`:

```toml
[ui]
theme = "blue"
```

or choose it with `tools/configure.py` (User interface). Then restart the
display:

```bash
sudo systemctl restart sonoscdplayer-oled.service
```

Built-in themes:

| Name | Look |
|---|---|
| `default` | Modern Hi-Fi: warm gold focus, green for playback |
| `blue` | Hi-Fi Blue: blue focus, green for playback |
| `high-contrast` | White on black, white focus; for grayscale displays |

The startup and shutdown screens, the "display can be swapped" screen and
the icons (warnings, empty disc) do not change with the theme.

## Your own theme

Copy a built-in theme and change the colors:

```bash
sudo mkdir -p /etc/sonoscdplayer/themes
sudo cp /opt/sonoscdplayer/src/sonoscdplayer/ui/themes/default.toml \
        /etc/sonoscdplayer/themes/mine.toml
sudo nano /etc/sonoscdplayer/themes/mine.toml
```

The file name without `.toml` is the theme name (`mine`); letters, digits,
`-` and `_`. Themes in `/etc/sonoscdplayer/themes` survive program updates
and replace a built-in theme of the same name.

```toml
name = "Mine"          # shown when choosing a theme

[colors]
background     = "#000000" # screen background
surface        = "#171B20" # header and footer strips, panels
primary        = "#F4F3F0" # main text: titles, menu entries
secondary      = "#A5ADB4" # supporting text: artist, subtitles
muted          = "#54606B" # hints, lines, inactive elements
accent         = "#C6A46A" # focus, selected row, track number
playing        = "#66C59D" # playback active, ready
warning        = "#E7AE67" # warnings and errors
selection_text = "#101318" # text on the accent color (selected row)
```

Colors are written as `"#RRGGBB"`. A role left out takes the color of the
default theme, so a theme can change just the accent. An invalid color, an
unknown role or a theme that cannot be found never stops the display: the
default color or theme is used and the journal says why
(`journalctl -u sonoscdplayer-oled.service`).

On an OLED, black pixels are off: a black background uses the least power
and avoids burn-in.

## Preview and comparison

`tools/theme_preview.py` draws a theme as one page with a fixed layout and
the same example data for every theme, so themes can be compared: the colors
of the roles (with their gray step on the SSD1327), eight screens (stopped,
playing, main menu, speakers, volume, power, a success and a warning notice)
as a color display shows them, and the same screens as the grayscale SSD1327
shows them. The screens are in English unless `--language de` is given.

```bash
cd /opt/sonoscdplayer
.venv/bin/python tools/theme_preview.py                   # the theme set in ui.toml
.venv/bin/python tools/theme_preview.py blue              # theme-blue.png
.venv/bin/python tools/theme_preview.py --all -d ~/themes # every theme
.venv/bin/python tools/theme_preview.py ~/test.toml -o test.png
```

When text and its background come out nearly the same gray on the SSD1327,
the page and the output say so. What the display really shows can be saved
with `tools/display_snapshot.py`
(see [Display configuration](DISPLAY_CONFIGURATION.md#saving-what-the-display-shows)).
