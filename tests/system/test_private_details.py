"""Private details are removed the same way wherever text leaves the device."""
from sonoscdplayer.system.private_details import without_private_details

HOME = '/' + 'home/someone/music/x.toml'
MAC_HOME = '/' + 'Users/someone/a'


def test_ids_addresses_and_home_paths_are_replaced():
    text = f'speaker RINCON_ABC123 in Sonos_HH1.2 at 192.0.2.7 read {HOME}, done'
    assert without_private_details(text) == (
        'speaker <speaker> in <household> at <address> read <path>, done')


def test_addresses_can_stay_for_the_log_download():
    text = 'speaker RINCON_ABC123 at 192.0.2.7'
    assert without_private_details(text, hide_addresses=False) == 'speaker <speaker> at 192.0.2.7'


def test_paths_end_at_quotes_and_colons_and_mac_paths_too():
    assert without_private_details(f"open '{HOME}': no") == "open '<path>': no"
    assert without_private_details(MAC_HOME + ' b') == '<path> b'


def test_version_numbers_are_not_addresses():
    assert without_private_details('version 0.10.0.1a') == 'version 0.10.0.1a'
