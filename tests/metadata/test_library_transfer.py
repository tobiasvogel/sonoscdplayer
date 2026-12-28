"""Library export/import: all-or-nothing validation, per-CD replacement, cover budget."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import sqlite3
import time
import zipfile

import pytest

from sonoscdplayer.metadata.cache import DiscCache
from sonoscdplayer.metadata.library_transfer import (
    InvalidArchive, LibraryImport, LibraryTransferWorkflow, _auto_name, _manual_name,
    export_archive, read_archive)
from sonoscdplayer.metadata.local_metadata import LocalDiscMetadata, LocalTrackMetadata
from sonoscdplayer.metadata.manual_edits import ManualEdits
from sonoscdplayer.metadata.musicbrainz import DiscIdentity

RELEASE = '12345678-1234-1234-1234-123456789abc'
JPEG = b'\xff\xd8\xff\xe0' + b'x' * 100
A = DiscIdentity('A' * 27 + '-', '1 2 30000 150 15000')
B = DiscIdentity('B' * 27 + '-', '1 1 20000 150')
C = DiscIdentity('C' * 27 + '-', '1 1 25000 150')


def local(album, tracks=2):
    return LocalDiscMetadata(album, 'Artist', tuple(
        LocalTrackMetadata(n, 180.5, f'Song {n}', None, None) for n in range(1, tracks + 1)),
        'absent')


def library(base):
    path, covers = base / 'metadata.sqlite3', base / 'covers'
    covers.mkdir()
    cache = DiscCache(path)
    cache.put(A, local('Album A'), release_id=RELEASE, match_method='manual',
              confidence_score=90, confirmed_by_user=True)
    cache.put(B, local('Album B', 1))
    ManualEdits(path).set(A, field='album', value='Corrected A')
    ManualEdits(path).set(C, field='artist', value='Only manual')
    (covers / _manual_name(A)).write_bytes(JPEG)
    (covers / _auto_name(RELEASE)).write_bytes(JPEG + b'auto')
    (covers / 'unrelated.jpg').write_bytes(JPEG)
    return path, covers


def export(path, covers):
    buffer = io.BytesIO()
    counts = export_archive(buffer, cache_path=path, cover_dir=covers, clock=lambda: 1_700_000_000)
    return buffer.getvalue(), counts


def test_export_contains_entries_manual_fields_and_own_covers_only(tmp_path):
    path, covers = library(tmp_path)
    data, counts = export(path, covers)
    assert counts == (3, 2)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = sorted(archive.namelist())
        document = json.loads(archive.read('library.json'))
    assert names == sorted(['library.json', 'covers/' + _manual_name(A),
                            'covers/' + _auto_name(RELEASE)])
    assert document['format'] == 'sonoscdplayer-library' and document['version'] == 1
    by_id = {entry['disc_id']: entry for entry in document['entries']}
    assert by_id[A.disc_id]['manual'] == {'album': 'Corrected A'}
    assert by_id[A.disc_id]['confirmed_by_user'] is True
    assert by_id[C.disc_id]['local'] is None
    assert str(tmp_path) not in json.dumps(document)


def test_round_trip_into_an_empty_device(tmp_path):
    (tmp_path / 'old').mkdir()
    path, covers = library(tmp_path / 'old')
    data, _ = export(path, covers)
    archive = tmp_path / 'library.zip'
    archive.write_bytes(data)
    new = tmp_path / 'new'
    new.mkdir()
    result = LibraryImport(new / 'metadata.sqlite3', new / 'covers').apply(archive)
    assert result == {'imported_count': 3, 'cover_count': 2, 'skipped_covers': 0}
    cache = DiscCache(new / 'metadata.sqlite3')
    restored = cache.get(A)
    assert restored.release_id == RELEASE and restored.confirmed_by_user
    assert restored.local == local('Album A')
    assert ManualEdits(new / 'metadata.sqlite3').get(A) == {'album': 'Corrected A'}
    assert ManualEdits(new / 'metadata.sqlite3').get(C) == {'artist': 'Only manual'}
    assert cache.get(C) is None
    assert (new / 'covers' / _manual_name(A)).read_bytes() == JPEG
    # Exporting the imported device again gives the same library.
    again, counts = export(new / 'metadata.sqlite3', new / 'covers')
    assert counts == (3, 2)
    with zipfile.ZipFile(io.BytesIO(again)) as one, zipfile.ZipFile(io.BytesIO(data)) as two:
        assert json.loads(one.read('library.json')) == json.loads(two.read('library.json'))


def test_import_replaces_same_cds_and_keeps_others(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    path, covers = library(source)
    data, _ = export(path, covers)
    archive = tmp_path / 'library.zip'
    archive.write_bytes(data)
    target = tmp_path / 'target'
    (target / 'covers').mkdir(parents=True)
    db = target / 'metadata.sqlite3'
    DiscCache(db).put(A, local('Local A'))
    ManualEdits(db).set(A, field='artist', value='Local artist')
    other = DiscIdentity('D' * 27 + '-', '1 1 22000 150')
    DiscCache(db).put(other, local('Only on device', 1))
    LibraryImport(db, target / 'covers').apply(archive)
    assert DiscCache(db).get(A).local.album == 'Album A'
    assert ManualEdits(db).get(A) == {'album': 'Corrected A'}  # file wins, also manual
    assert DiscCache(db).get(other).local.album == 'Only on device'


def write_zip(path, document, files=()):
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('library.json', json.dumps(document))
        for name, data in files:
            archive.writestr(name, data)


def valid_document(tmp_path):
    source = tmp_path / 'valid'
    source.mkdir()
    data, _ = export(*library(source))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return json.loads(archive.read('library.json'))


@pytest.mark.parametrize('change', [
    lambda d: d.update(version=2),
    lambda d: d.update(format='other'),
    lambda d: d['entries'][0].update(toc='../../etc'),
    lambda d: d['entries'][0].update(release_id='not-a-release'),
    lambda d: d['entries'][0].update(extra=1),
    lambda d: d['entries'][0]['manual'].update(album='x' * 500),
    lambda d: d['entries'].append(dict(d['entries'][0])),
])
def test_invalid_documents_change_nothing(tmp_path, change):
    document = valid_document(tmp_path)
    change(document)
    archive = tmp_path / 'bad.zip'
    write_zip(archive, document)
    db = tmp_path / 'device.sqlite3'
    DiscCache(db).put(B, local('Keep me', 1))
    with pytest.raises(InvalidArchive):
        LibraryImport(db, tmp_path / 'covers').apply(archive)
    assert DiscCache(db).get(B).local.album == 'Keep me'


def test_damaged_cover_does_not_prevent_restoring_the_library(tmp_path):
    path, covers = library(tmp_path)
    (covers / _manual_name(A)).write_bytes(b'broken')
    data, counts = export(path, covers)
    archive = tmp_path / 'library.zip'
    archive.write_bytes(data)
    entries, restored = read_archive(archive)
    assert counts == (3, 1)
    assert len(entries) == 3
    assert restored == {_auto_name(RELEASE): JPEG + b'auto'}


def test_unexpected_or_non_jpeg_files_are_rejected(tmp_path):
    document = valid_document(tmp_path)
    for files in ([('covers/../../evil.jpg', JPEG)], [('covers/' + 'a' * 64 + '.jpg', JPEG)],
                  [('covers/' + _manual_name(A), b'GIF89a')], [('notes.txt', b'x')]):
        archive = tmp_path / 'bad.zip'
        write_zip(archive, document, files)
        with pytest.raises(InvalidArchive):
            read_archive(archive)
    (tmp_path / 'junk.zip').write_bytes(b'not a zip')
    with pytest.raises(InvalidArchive):
        read_archive(tmp_path / 'junk.zip')


def test_covers_stop_at_budget_manual_first(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    path, covers = library(source)
    big = b'\xff\xd8\xff' + b'b' * (700 * 1024)
    (covers / _manual_name(A)).write_bytes(big)
    (covers / _auto_name(RELEASE)).write_bytes(big)
    data, _ = export(path, covers)
    archive = tmp_path / 'library.zip'
    archive.write_bytes(data)
    ui = tmp_path / 'ui.toml'
    ui.write_text('[ui.cover]\nbudget_mb = 1\n')
    target = tmp_path / 'target'
    target.mkdir()
    result = LibraryImport(target / 'm.sqlite3', target / 'covers', ui).apply(archive)
    assert (result['cover_count'], result['skipped_covers']) == (1, 1)
    assert (target / 'covers' / _manual_name(A)).exists()
    assert not (target / 'covers' / _auto_name(RELEASE)).exists()


def test_workflow_runs_with_inserted_cd_and_deletes_staged_file(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    data, _ = export(*library(source))
    staging = tmp_path / 'staging'
    staging.mkdir()
    upload = 'a' * 32
    (staging / (upload + '.zip')).write_bytes(data)

    class Parent:
        destructive_maintenance_pending = False

        def library_snapshot(self):
            return {'ok': True, 'library': {'status': 'ready'}}

    class Worker(LibraryTransferWorkflow, Parent):
        pass
    worker = Worker()
    with ThreadPoolExecutor(max_workers=1) as executor:
        worker._executor = executor
        worker._init_library_transfer(tmp_path / 'device.sqlite3', tmp_path / 'covers', None, staging)
        worker._maintenance_job = worker._library_manage_job = None
        worker._edit_jobs, worker._cover_pending, worker._release_selection = [], None, None
        worker._last_toc = object()  # a CD is inserted: import is still allowed
        with pytest.raises(ValueError):
            worker.enqueue_library_import('../x')
        worker._maintenance_job = object()
        with pytest.raises(RuntimeError, match='pending'):
            worker.enqueue_library_import(upload)
        worker._maintenance_job = None
        seq = worker.enqueue_library_import(upload)
        assert not worker.destructive_maintenance_pending  # playback is not blocked
        with pytest.raises(RuntimeError):
            worker.enqueue_library_import(upload)
        for _ in range(400):
            if worker._poll_library_transfer():
                break
            time.sleep(0.005)
        state = worker.library_snapshot()['library']['transfer']
        assert state['status'] == 'ready' and state['seq'] > seq
        assert state['imported_count'] == 3
        assert not (staging / (upload + '.zip')).exists()
        # A broken file reports a known error key and is deleted as well.
        (staging / (upload + '.zip')).write_bytes(b'broken')
        worker.enqueue_library_import(upload)
        for _ in range(400):
            if worker._poll_library_transfer():
                break
            time.sleep(0.005)
        state = worker.library_snapshot()['library']['transfer']
        assert state['error'] == 'metadata.error.library_import_invalid'
        assert not (staging / (upload + '.zip')).exists()


def test_damaged_rows_are_left_out_of_the_export(tmp_path):
    path, covers = library(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE discs SET toc='bad toc' WHERE disc_id=?", (B.disc_id,))
    data, counts = export(path, covers)
    assert counts[0] == 2
    archive = tmp_path / 'library.zip'
    archive.write_bytes(data)
    read_archive(archive)


@pytest.mark.parametrize('limit', ['MAX_JSON_BYTES', 'MAX_ARCHIVE_BYTES'])
def test_export_refuses_files_above_the_import_limit(tmp_path, monkeypatch, limit):
    from sonoscdplayer.metadata import library_transfer as transfer

    path, covers = library(tmp_path)
    data, _ = export(path, covers)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        size = (archive.getinfo('library.json').file_size
                if limit == 'MAX_JSON_BYTES' else len(data))
    monkeypatch.setattr(transfer, limit, size)
    assert export(path, covers)[1] == (3, 2)
    monkeypatch.setattr(transfer, limit, size - 1)
    with pytest.raises(ValueError, match='too large'):
        export(path, covers)


def test_oversized_cli_export_leaves_no_unusable_file(tmp_path, monkeypatch):
    from sonoscdplayer.metadata import library_transfer as transfer

    path, covers = library(tmp_path)
    target = tmp_path / 'out.zip'
    monkeypatch.setattr(transfer, 'MAX_ARCHIVE_BYTES', 1)
    with pytest.raises(SystemExit):
        transfer.main(['--output', str(target), '--db', str(path), '--covers', str(covers)])
    assert not target.exists()


def test_command_line_export_never_overwrites(tmp_path, capsys):
    from sonoscdplayer.metadata.library_transfer import main
    path, covers = library(tmp_path)
    target = tmp_path / 'out.zip'
    assert main(['--output', str(target), '--db', str(path), '--covers', str(covers)]) == 0
    assert 'Exported 3 CDs and 2 covers' in capsys.readouterr().out
    read_archive(target)
    with pytest.raises(SystemExit):
        main(['--output', str(target), '--db', str(path), '--covers', str(covers)])
