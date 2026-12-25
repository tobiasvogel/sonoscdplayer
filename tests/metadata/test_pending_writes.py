"""The shared check for queued or running metadata writes."""
from types import SimpleNamespace

import pytest

from sonoscdplayer.metadata.pending_writes import (METADATA_WRITE_JOBS, pending_metadata_write,
                                                   refuse_if_metadata_write_pending)


def idle_worker():
    worker = SimpleNamespace(**{job_attribute: None for job_attribute, _ in METADATA_WRITE_JOBS})
    worker._edit_jobs = []
    return worker


def test_an_idle_worker_has_no_pending_write():
    assert pending_metadata_write(idle_worker()) is None
    refuse_if_metadata_write_pending(idle_worker())


@pytest.mark.parametrize('job_attribute, write_name', METADATA_WRITE_JOBS)
def test_every_kind_of_write_is_seen(job_attribute, write_name):
    worker = idle_worker()
    setattr(worker, job_attribute, ['queued edit'] if job_attribute == '_edit_jobs' else object())
    with pytest.raises(RuntimeError, match=f'{write_name} still pending'):
        refuse_if_metadata_write_pending(worker)
    assert pending_metadata_write(worker, ignored_job_attributes=(job_attribute,)) is None


def test_a_workflow_used_on_its_own_lacks_the_other_attributes():
    assert pending_metadata_write(SimpleNamespace(_release_selection=None)) is None
    assert pending_metadata_write(SimpleNamespace(_release_selection=object())) == 'release selection'
