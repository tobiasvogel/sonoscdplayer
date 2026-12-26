"""128x128 image fitting and output packing, independent of the UI layout."""
from PIL import Image, ImageOps


def fitted_rgb(image):
    """Fit an image on a black 128x128 canvas, compositing transparency."""
    if not 1 <= image.width <= 4096 or not 1 <= image.height <= 4096:
        raise ValueError('invalid image dimensions')
    rgba = image.convert('RGBA')
    rgba = Image.alpha_composite(Image.new('RGBA', rgba.size, (0, 0, 0, 255)), rgba)
    fitted = ImageOps.contain(rgba.convert('RGB'), (128, 128),
                             method=Image.Resampling.LANCZOS)
    canvas = Image.new('RGB', (128, 128), 'black')
    canvas.paste(fitted, ((128-fitted.width)//2, (128-fitted.height)//2))
    return canvas


def image_to_frame(image, *, color=False):
    """Pack the shared canvas as RGB565 or the established grayscale frame."""
    if color:
        from sonoscdplayer.hardware.displays.rgb565 import image_to_frame as pack
        return pack(fitted_rgb(image), (128, 128))
    # Preserve the established grayscale-before-resampling output exactly.
    from sonoscdplayer.hardware.displays.ssd1327 import Framebuffer
    if not 1 <= image.width <= 4096 or not 1 <= image.height <= 4096:
        raise ValueError('invalid image dimensions')
    rgba = image.convert('RGBA')
    mono = Image.alpha_composite(Image.new('RGBA', rgba.size, (0, 0, 0, 255)), rgba).convert('L')
    fitted = ImageOps.contain(mono, (128, 128), method=Image.Resampling.LANCZOS)
    canvas = Image.new('L', (128, 128), 0)
    canvas.paste(fitted, ((128-fitted.width)//2, (128-fitted.height)//2))
    pixels = canvas.tobytes()
    frame = Framebuffer()
    frame.data[:] = bytes((((pixels[i]*15+127)//255) << 4) |
                          ((pixels[i+1]*15+127)//255) for i in range(0, len(pixels), 2))
    return frame


def frame_to_image(frame):
    """What a frame shows, as an image (L for grayscale and 1-bit, RGB for RGB565).

    The inverse of ``image_to_frame`` up to the panel's color depth; used for
    display snapshots. A character LCD's text frame becomes a picture of the LCD.
    """
    from sonoscdplayer.ui.displays.backend import CharacterFrame
    if isinstance(frame, CharacterFrame):
        from sonoscdplayer.ui.renderers.character_lcd import character_frame_image
        return character_frame_image(frame)
    if getattr(frame, 'pixel_format', None) == 'rgb565':
        pixel_bytes = frame.data
        pixels = bytearray()
        for index in range(0, len(pixel_bytes), 2):
            value = (pixel_bytes[index] << 8) | pixel_bytes[index + 1]
            red, green, blue = value >> 11, (value >> 5) & 0x3f, value & 0x1f
            pixels += bytes(((red * 255 + 15) // 31, (green * 255 + 31) // 63,
                             (blue * 255 + 15) // 31))
        return Image.frombytes('RGB', (frame.width, frame.height), bytes(pixels))
    if getattr(frame, 'pixel_format', None) == 'mono1-vlsb':
        # One byte = 8 pixels stacked vertically, lowest bit on top (SH1107).
        width, height, pixel_bytes = frame.width, frame.height, frame.data
        pixels = bytes(255 if pixel_bytes[(y // 8) * width + x] & (1 << (y % 8)) else 0
                       for y in range(height) for x in range(width))
        return Image.frombytes('L', (width, height), pixels)
    pixel_bytes = bytes(frame.data)
    if len(pixel_bytes) != 128 * 128 // 2:
        raise ValueError('unknown frame format')
    pixels = bytearray()
    for byte in pixel_bytes:
        pixels += bytes(((byte >> 4) * 17, (byte & 0x0f) * 17))
    return Image.frombytes('L', (128, 128), bytes(pixels))
