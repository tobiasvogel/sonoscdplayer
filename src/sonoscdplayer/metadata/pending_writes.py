"""One check for "is another metadata write still queued or running?".

All writes run one after another on the single metadata executor, so two of
them can never damage the database together. The check keeps the results
understandable: a reset, an import or a library change waits until certain
other writes are done, and the browser gets a clear "... still pending".
Each caller names the writes it waits for.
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

#: The writes each operation waits for (unchanged from before the merge).
WRITES_BEFORE_DISC_RESET = ('_reset_job', '_edit_jobs', '_release_selection', '_cover_pending',
                            '_maintenance_job', '_library_manage_job')
WRITES_BEFORE_LIBRARY_IMPORT = ('_reset_job', '_edit_jobs', '_release_selection',
                                '_cover_pending', '_maintenance_job', '_library_manage_job')
WRITES_BEFORE_LIBRARY_MAINTENANCE = ('_reset_job', '_edit_jobs', '_release_selection',
                                     '_cover_pending', '_library_manage_job', '_import_job')
WRITES_BEFORE_LIBRARY_EDIT = ('_reset_job',)
WRITES_BEFORE_RELEASE_SELECTION = ('_edit_jobs', '_release_selection')


def pending_metadata_write(worker, checked_job_attributes) -> str | None:
    """Name of the first pending write among checked_job_attributes, or None.

    A workflow used on its own lacks the attributes of the others; they count
    as not pending.
    """
    for job_attribute, write_name in METADATA_WRITE_JOBS:
        if job_attribute in checked_job_attributes and getattr(worker, job_attribute, None):
            return write_name
    return None


def refuse_if_metadata_write_pending(worker, checked_job_attributes) -> None:
    """Raise RuntimeError('<write> still pending') if one of the checked writes is pending."""
    write_name = pending_metadata_write(worker, checked_job_attributes)
    if write_name is not None:
        raise RuntimeError(f'{write_name} still pending')
