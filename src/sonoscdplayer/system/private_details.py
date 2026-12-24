"""Remove private details from text that leaves the device or reaches a screen.

Speaker IDs (RINCON_...), Sonos household IDs, IPv4 addresses and home
paths are replaced by placeholders. Used for player errors on the About
page, for the log download and for reasons shown when the player refuses a
command. Standard library only.
"""
import re

SPEAKER_ID = re.compile(r'RINCON_[0-9A-Za-z]+')
HOUSEHOLD_ID = re.compile(r'Sonos_[0-9A-Za-z.]+')
IPV4_ADDRESS = re.compile(r'(?<![\w])(?:\d{1,3}\.){3}\d{1,3}(?![\w])')
# A home directory path up to the next space, comma, semicolon, colon or quote.
HOME_PATH = re.compile(r'/(?:home|Users)/[^\s,;:\'"]+')


def without_private_details(text, *, hide_addresses=True):
    """``text`` with speaker and household IDs, home paths and (by default) IPv4
    addresses replaced by ``<speaker>``, ``<household>``, ``<path>`` and
    ``<address>``. The log download keeps addresses: they help with support
    and are local to the user's network."""
    text = SPEAKER_ID.sub('<speaker>', text)
    text = HOUSEHOLD_ID.sub('<household>', text)
    if hide_addresses:
        text = IPV4_ADDRESS.sub('<address>', text)
    return HOME_PATH.sub('<path>', text)
