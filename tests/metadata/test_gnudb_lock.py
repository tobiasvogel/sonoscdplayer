"""GnuDB stays locked until GnuDB confirms the registration for automated queries."""
import pytest

from sonoscdplayer.metadata import gnudb
from sonoscdplayer.metadata.worker import gnudb_enabled_but_locked, gnudb_settings_from_config

pytestmark = pytest.mark.gnudb_locked


def test_lock_is_on_in_the_shipped_code():
    assert gnudb.GNUDB_QUERIES_ALLOWED is False


def test_enabled_in_the_configuration_has_no_effect():
    enabled, _, _ = gnudb_settings_from_config({'gnudb': {'enabled': True}})
    assert enabled is False
    assert gnudb_enabled_but_locked({'gnudb': {'enabled': True}}) is True
    assert gnudb_enabled_but_locked({'gnudb': {'enabled': False}}) is False


def test_every_request_refuses_even_when_called_directly():
    def opener_that_must_not_be_called(*_arguments, **_keywords):
        raise AssertionError('GnuDB request despite the lock')
    with pytest.raises(gnudb.GnuDBLockedError):
        gnudb._get('cddb query 00000000 1 150 2', opener=opener_that_must_not_be_called,
                   timeout_seconds=5, endpoint=gnudb.ENDPOINT)


def test_configure_tool_does_not_offer_the_switch():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / 'tools' / 'configure.py'
    spec = importlib.util.spec_from_file_location('configure_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert ('metadata.gnudb', 'enabled') not in module.PROVIDER_MENU_GROUP[1]
    assert ('metadata.gnudb', 'timeout_seconds') in module.PROVIDER_MENU_GROUP[1]
