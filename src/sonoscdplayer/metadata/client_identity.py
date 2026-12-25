"""How the player names itself to MusicBrainz, GnuDB and the Cover Art Archive.

MusicBrainz asks every program for a meaningful User-Agent with name, version
and contact; the same name and version go into the GnuDB hello. The version
comes from the VERSION file, so it can no longer fall behind a release.
"""
from __future__ import annotations

from sonoscdplayer.system.version import release

PROGRAM_NAME = 'SonosCDPlayer'
PROJECT_URL = 'https://github.com/tobiasvogel/sonoscdplayer'

#: The number in VERSION ('unknown' if it cannot be read); never contains a space.
PROGRAM_VERSION = release()

#: Sent as the User-Agent header with every metadata and cover request.
USER_AGENT = f'{PROGRAM_NAME}/{PROGRAM_VERSION} ({PROJECT_URL})'


def cddb_hello(username: str, hostname: str) -> str:
    """The four space-separated fields of a CDDB hello: user, host, program, version."""
    return f'{username} {hostname} {PROGRAM_NAME} {PROGRAM_VERSION}'
