"""The shared check for queued or running metadata writes."""
from types import SimpleNamespace

import pytest

from sonoscdplayer.metadata import pending_writes
from sonoscdplayer.metadata.pending_writes import (METADATA_WRITE_JOBS, pending_metadata_write,
                                                   refuse_if_metadata_write_pending)

ALL_JOB_ATTRIBUTES = tuple(job_attribute for job_attribute, _ in METADATA_WRITE_JOBS)


def idle_worker():
    worker = SimpleNamespace(**{job_attribute: None for job_attribute in ALL_JOB_ATTRIBUTES})
    worker._edit_jobs = []
    return worker


def worker_with_pending(job_attribute):
    worker = idle_worker()
    setattr(worker, job_attribute, ['queued edit'] if job_attribute == '_edit_jobs' else object())
    return worker


def test_an_idle_worker_has_no_pending_write():
    assert pending_metadata_write(idle_worker(), ALL_JOB_ATTRIBUTES) is None
    refuse_if_metadata_write_pending(idle_worker(), ALL_JOB_ATTRIBUTES)


@pytest.mark.parametrize('job_attribute, write_name', METADATA_WRITE_JOBS)
def test_every_kind_of_write_is_named(job_attribute, write_name):
    with pytest.raises(RuntimeError, match=f'{write_name} still pending'):
        refuse_if_metadata_write_pending(worker_with_pending(job_attribute), ALL_JOB_ATTRIBUTES)


@pytest.mark.parametrize('checked_job_attributes, not_waited_for', [
    (pending_writes.WRITES_BEFORE_DISC_RESET, {'_import_job'}),
    (pending_writes.WRITES_BEFORE_LIBRARY_IMPORT, {'_import_job'}),
    (pending_writes.WRITES_BEFORE_LIBRARY_MAINTENANCE, {'_maintenance_job'}),
    (pending_writes.WRITES_BEFORE_LIBRARY_EDIT, set(ALL_JOB_ATTRIBUTES) - {'_reset_job'}),
    (pending_writes.WRITES_BEFORE_RELEASE_SELECTION,
     set(ALL_JOB_ATTRIBUTES) - {'_edit_jobs', '_release_selection'}),
])
def test_each_operation_keeps_its_own_list(checked_job_attributes, not_waited_for):
    for job_attribute in ALL_JOB_ATTRIBUTES:
        found = pending_metadata_write(worker_with_pending(job_attribute), checked_job_attributes)
        assert (found is None) == (job_attribute in not_waited_for), job_attribute


def test_a_workflow_used_on_its_own_lacks_the_other_attributes():
    checked = pending_writes.WRITES_BEFORE_RELEASE_SELECTION
    assert pending_metadata_write(SimpleNamespace(_release_selection=None), checked) is None
    assert pending_metadata_write(SimpleNamespace(_release_selection=object()),
                                  checked) == 'release selection'
