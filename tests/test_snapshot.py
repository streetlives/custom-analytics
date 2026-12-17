"""Tests for location_category_snapshot.py with mocked Postgres/BigQuery."""
import datetime
import io
import sys
from unittest import mock

import pytest

import location_category_snapshot as snapshot


class FakeCursor:
    def __init__(self, rows, columns):
        self._rows = rows
        self._columns = columns

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    @property
    def description(self):
        return [(name,) for name in self._columns]

    def execute(self, *args, **kwargs):
        pass

    def fetchall(self):
        # psycopg2 returns tuples in column order; fetch_snapshot builds the
        # dicts itself with dict(zip(names, row)), so hand it tuples.
        return [
            tuple(row[name] for name in self._columns) if isinstance(row, dict) else row
            for row in self._rows
        ]


def make_conn(rows=None, columns=None):
    """A fake read-only connection that yields the given snapshot rows."""
    rows = rows if rows is not None else []
    columns = columns or snapshot.COLUMN_NAMES
    conn = mock.MagicMock(name='connection')
    conn.cursor.return_value = FakeCursor(rows, columns)
    conn.__enter__.return_value = conn
    return conn


def make_rows(observed_at):
    """One valid snapshot row: a single location with one service."""
    row = {
        'snapshot_observed_at': observed_at,
        'snapshot_date_ny': observed_at.date(),
        'location_id': '11111111-1111-1111-1111-111111111111',
        'canonical_slug': 'some-shelter',
        'observed_path_slug': 'some-shelter',
        'normalized_page_path': '/locations/some-shelter',
        'slug_kind': 'canonical',
        'slug_collision': False,
        'hidden_from_search': False,
        'has_closure_event': False,
        'service_id': '22222222-2222-2222-2222-222222222222',
        'taxonomy_id': '33333333-3333-3333-3333-333333333333',
        'taxonomy_name': 'Soup kitchens',
        'taxonomy_parent_name': 'Food',
        'raw_parent_category': 'Food',
        'reporting_parent_category': 'Food',
        'service_has_holiday_schedule': False,
    }
    return [row]


class TestFetchSnapshot:
    def test_reads_rows_and_stringifies_uuids(self):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        conn = make_conn(make_rows(observed_at))
        rows = snapshot.fetch_snapshot(conn)
        assert rows[0]['location_id'] == '11111111-1111-1111-1111-111111111111'
        assert rows[0]['service_id'] == '22222222-2222-2222-2222-222222222222'
        conn.rollback.assert_called_once()

    def test_rejects_unexpected_column_order(self):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        conn = make_conn(make_rows(observed_at), columns=['wrong', 'columns'])
        with pytest.raises(RuntimeError, match='Unexpected snapshot columns'):
            snapshot.fetch_snapshot(conn)


class TestSummarize:
    def test_summary_of_a_single_location(self):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        summary = snapshot.summarize(make_rows(observed_at))
        assert summary['row_count'] == 1
        assert summary['location_count'] == 1
        assert summary['state_sha256']

    def test_rejects_rows_with_mixed_observation_times(self):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        rows = make_rows(observed_at) + make_rows(observed_at + datetime.timedelta(seconds=1))
        with pytest.raises(RuntimeError, match='distinct observation times'):
            snapshot.summarize(rows)


class TestDiffSnapshots:
    def test_added_and_removed_locations(self):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        before = make_rows(observed_at)
        after = make_rows(observed_at)
        after[0]['location_id'] = '99999999-9999-9999-9999-999999999999'
        changes = snapshot.diff_snapshots(before, after)
        assert changes['added_locations'] == ['99999999-9999-9999-9999-999999999999']
        assert changes['removed_locations'] == ['11111111-1111-1111-1111-111111111111']

    def test_changed_field_detection(self):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        before = make_rows(observed_at)
        after = make_rows(observed_at)
        after[0]['hidden_from_search'] = True
        changes = snapshot.diff_snapshots(before, after)
        assert changes['changed_field_counts'] == {'hidden_from_search': 1}


class TestMain:
    def test_dry_run_succeeds_and_touches_no_bigquery(self, capsys, monkeypatch):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        conn = make_conn(make_rows(observed_at))
        monkeypatch.setattr(snapshot, 'connect', mock.MagicMock(return_value=conn))
        monkeypatch.setattr(
            'sys.argv', ['location_category_snapshot.py', '--dry-run']
        )
        with mock.patch.object(snapshot, 'BigQueryStore') as store:
            snapshot.main()
        store.assert_not_called()
        assert 'row_count' in capsys.readouterr().out

    def test_dry_run_failure_exits_nonzero(self, monkeypatch):
        bad_conn = make_conn([], columns=['wrong'])
        monkeypatch.setattr(snapshot, 'connect', mock.MagicMock(return_value=bad_conn))
        monkeypatch.setattr(
            'sys.argv', ['location_category_snapshot.py', '--dry-run']
        )
        with mock.patch.object(sys, 'stderr', new=io.StringIO()):
            with pytest.raises(SystemExit) as exc:
                snapshot.main()
        assert exc.value.code == 1

    def test_bigquery_failure_exits_nonzero(self, monkeypatch):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        conn = make_conn(make_rows(observed_at))
        monkeypatch.setattr(snapshot, 'connect', mock.MagicMock(return_value=conn))
        monkeypatch.setattr(
            'sys.argv', ['location_category_snapshot.py']
        )
        monkeypatch.setenv('SNAPSHOT_BQ_PROJECT', 'proj')
        monkeypatch.setenv('SNAPSHOT_BQ_DATASET', 'ds')
        store = mock.MagicMock(name='store')
        store.previous_snapshot.return_value = (None, [])
        store.append_snapshot.side_effect = Exception('BigQuery is down')
        store.log_run.return_value = None
        with mock.patch.object(snapshot, 'BigQueryStore', return_value=store):
            with mock.patch.object(sys, 'stderr', new=io.StringIO()):
                with pytest.raises(SystemExit) as exc:
                    snapshot.main()
        assert exc.value.code == 1
        # The failed run is still logged to the runs table.
        store.log_run.assert_called_once()
        logged_run = store.log_run.call_args.args[0]
        assert logged_run['status'] == 'failed'
        assert 'BigQuery is down' in logged_run['error']

    def test_bigquery_success_appends_snapshot_and_succeeded_run(self, monkeypatch):
        observed_at = datetime.datetime(2026, 12, 16, 12, 0, 0)
        conn = make_conn(make_rows(observed_at))
        monkeypatch.setattr(snapshot, 'connect', mock.MagicMock(return_value=conn))
        monkeypatch.setattr('sys.argv', ['location_category_snapshot.py'])
        monkeypatch.setenv('SNAPSHOT_BQ_PROJECT', 'proj')
        monkeypatch.setenv('SNAPSHOT_BQ_DATASET', 'ds')
        store = mock.MagicMock(name='store')
        store.previous_snapshot.return_value = (None, [])
        with mock.patch.object(snapshot, 'BigQueryStore', return_value=store):
            snapshot.main()
        store.append_snapshot.assert_called_once()
        run_id, rows = store.append_snapshot.call_args.args
        # main() hands the store the raw snapshot rows; BigQueryStore is the
        # layer that stamps them with run_id/schema_version (asserted in
        # TestAppendSnapshot below), so here the same run_id must appear in
        # the succeeded run record.
        assert rows == snapshot.fetch_snapshot(conn)
        store.log_run.assert_called_once()
        logged = store.log_run.call_args.args[0]
        assert logged['status'] == 'succeeded'
        assert logged['run_id'] == run_id


class TestAppendSnapshot:
    def test_store_enriches_rows_with_run_id(self):
        """The run_id trusted above is added by the store, not main()."""
        store = object.__new__(snapshot.BigQueryStore)  # skip bigquery.Client
        store.bigquery = mock.MagicMock(name='bigquery-module')
        store.snapshots_table = 'proj.ds.location_category_snapshots'
        with mock.patch.object(snapshot.BigQueryStore, '_load') as load:
            store.append_snapshot('run-abc', [{'location_id': 'x'}])
        load.assert_called_once()
        _table, columns, loaded_rows = load.call_args.args
        assert loaded_rows == [{
            'location_id': 'x',
            'run_id': 'run-abc',
            'schema_version': snapshot.SCHEMA_VERSION,
        }]
        assert columns[0] == ('run_id', 'STRING')


class TestConnectUsesSharedHelper:
    def test_connect_goes_through_db(self, monkeypatch):
        """The CLI must use db.py, not its own psycopg2.connect call."""
        with mock.patch('db.connect') as db_connect:
            db_connect.return_value = mock.MagicMock()
            conn = snapshot.connect()
        db_connect.assert_called_once()
        conn.set_session.assert_called_once_with(readonly=True)

    def test_connect_is_read_only_and_verified(self, monkeypatch):
        for name in ('DATABASE_HOST', 'DATABASE_NAME', 'DATABASE_USER', 'DATABASE_PASSWORD'):
            monkeypatch.setenv(name, 'x')
        with mock.patch('psycopg2.connect') as connect:
            snapshot.connect()
        kwargs = connect.call_args.kwargs
        assert kwargs['sslmode'] == 'verify-full'
        assert kwargs['options'] == '-c default_transaction_read_only=on'
