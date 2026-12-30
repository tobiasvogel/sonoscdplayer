"""Shared test setup."""
import pytest


@pytest.fixture(autouse=True)
def allow_gnudb_queries_in_tests(monkeypatch, request):
    """The GnuDB code stays tested while it is locked for real use.

    Tests of the lock itself are marked ``gnudb_locked`` and keep it.
    """
    if request.node.get_closest_marker('gnudb_locked') is None:
        from sonoscdplayer.metadata import gnudb
        monkeypatch.setattr(gnudb, 'GNUDB_QUERIES_ALLOWED', True)
