"""One check for "is another metadata write still queued or running?".

All writes run one after another on the single metadata executor, so two of
them can never damage the database together. The check keeps the results
understandable: a reset, an import or a library change waits until the other
writes are done, and the browser gets a clear "... still pending".
"""
from __future__ import annotations

#: Worker attribute of each kind of write and how a refusal names it, in the
#: order they are checked. An attribute is "pending" while it is not None (or,
#: for the list of manual edits, not empty).
METADATA_WRITE_JOBS = (
    ('_reset_job', 'disc reset'),
    ('_edit_jobs', 'manual edits'),
    ('_release_selection', 'release selection'),
    ('_cover_pending', 'cover operation'),
    ('_maintenance_job', 'library write'),
    ('_library_manage_job', 'library write'),
    ('_import_job', 'library import'),
)


def pending_metadata_write(worker, *, ignored_job_attributes=()) -> str | None:
    """Name of the first pending write of this worker, or None.

    A workflow used on its own lacks the attributes of the others; they count
    as not pending.
    """
    for job_attribute, write_name in METADATA_WRITE_JOBS:
        if job_attribute in ignored_job_attributes:
            continue
        if getattr(worker, job_attribute, None):
            return write_name
    return None


def refuse_if_metadata_write_pending(worker, *, ignored_job_attributes=()) -> None:
    """Raise RuntimeError('<write> still pending') if another write is pending."""
    write_name = pending_metadata_write(worker, ignored_job_attributes=ignored_job_attributes)
    if write_name is not None:
        raise RuntimeError(f'{write_name} still pending')
