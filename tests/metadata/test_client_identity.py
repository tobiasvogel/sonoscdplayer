"""The program name and version sent to MusicBrainz, GnuDB and the Cover Art Archive."""
import tempfile
import urllib.error

from sonoscdplayer.metadata import gnudb, musicbrainz
from sonoscdplayer.metadata.client_identity import PROGRAM_VERSION, USER_AGENT, cddb_hello
from sonoscdplayer.metadata.cover_store import CoverPolicy, CoverStore
from sonoscdplayer.system.version import release

SOME_RELEASE_ID = '12345678-1234-1234-1234-123456789abc'


def test_user_agent_carries_the_version_from_the_version_file():
    assert PROGRAM_VERSION == release()
    assert USER_AGENT == ('SonosCDPlayer/' + release()
                          + ' (https://github.com/tobiasvogel/sonoscdplayer)')


def test_musicbrainz_and_gnudb_use_the_shared_user_agent():
    assert musicbrainz.USER_AGENT is USER_AGENT
    assert gnudb.USER_AGENT is USER_AGENT


def test_cover_download_sends_the_shared_user_agent():
    sent_user_agents = []

    def opener(request, timeout):
        sent_user_agents.append(request.get_header('User-agent'))
        raise urllib.error.URLError('no network in tests')

    with tempfile.TemporaryDirectory() as directory:
        CoverStore(directory).get_or_download(SOME_RELEASE_ID, policy=CoverPolicy(enabled=True),
                                              opener=opener)
    assert sent_user_agents == [USER_AGENT]


def test_cddb_hello_has_four_fields_and_the_version():
    hello = cddb_hello('anonymous', 'localhost')
    assert hello.split(' ') == ['anonymous', 'localhost', 'SonosCDPlayer', PROGRAM_VERSION]
    assert gnudb.HELLO == hello
    assert gnudb.hello_for_contact('someone@example.org') == cddb_hello('someone', 'example.org')
