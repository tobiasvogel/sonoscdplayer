"""Offline metadata comparison for the trusted native swap renderer.

This is a build consistency check, not a hardware probe or executable
attestation. Only an administrator-owned, reviewed binary may be executed.
"""


def matches_swap_metadata(output, config, spec):
    """Require an unambiguous, complete version-1 dry-run record."""
    if not isinstance(output, str) or len(output) > 1024:
        return False
    lines = output.strip().splitlines()
    if len(lines) != 1:
        return False
    fields = {}
    dimensions = []
    for token in lines[0].split():
        key, sep, value = token.partition('=')
        if not sep:
            dimensions.append(token)
            continue
        if not key or not value or '=' in value or key in fields:
            return False
        fields[key] = value
    if dimensions != ['128x128']:
        return False
    # Language is chosen independently by the native UI state reader. It is
    # not a hardware parameter, but the record must contain exactly one.
    if not fields.pop('language', ''):
        return False
    expected = {
        'phase': 'swap_wait', 'backend': spec.controller,
        'format': spec.pixel_format, 'size': str(32768 if spec.color else 8192),
        'config_version': '1', 'interface': config.interface,
        'spi_bus': str(config.spi_bus), 'spi_device': str(config.spi_device),
        'dc_pin': str(config.dc_pin), 'rst_pin': str(config.rst_pin),
        'spi_hz': str(config.spi_hz), 'rotation': str(config.rotation),
        'color_order': config.color_order,
    }
    return fields == expected and config.controller == spec.controller
