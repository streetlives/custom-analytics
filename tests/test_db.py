"""Tests for db.py: TLS policy, read-only sessions, timeouts, cleanup."""
from unittest import mock

import psycopg2
import pytest

import db


def _set_env(monkeypatch, **overrides):
    env = {
        'DATABASE_HOST': 'db.example.internal',
        'DATABASE_NAME': 'streetlives',
        'DATABASE_USER': 'analytics',
        'DATABASE_PASSWORD': 'secret',
        'DATABASE_PORT': '5432',
    }
    env.update(overrides)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env


class TestSslmode:
    def test_default_is_verify_full(self, monkeypatch):
        monkeypatch.delenv('DATABASE_SSLMODE', raising=False)
        assert db.sslmode() == 'verify-full'

    @pytest.mark.parametrize('weak', ['disable', 'allow', 'prefer', 'require', 'verify-ca'])
    def test_weaker_sslmodes_are_rejected(self, monkeypatch, weak):
        monkeypatch.setenv('DATABASE_SSLMODE', weak)
        with pytest.raises(ValueError, match='DATABASE_SSLMODE'):
            db.sslmode()

    def test_verify_full_accepted_case_insensitively(self, monkeypatch):
        monkeypatch.setenv('DATABASE_SSLMODE', 'Verify-Full')
        assert db.sslmode() == 'verify-full'

    def test_empty_string_keeps_default(self, monkeypatch):
        monkeypatch.setenv('DATABASE_SSLMODE', '  ')
        assert db.sslmode() == 'verify-full'


class TestConnectTimeout:
    def test_default_is_ten_seconds(self, monkeypatch):
        monkeypatch.delenv('DATABASE_CONNECT_TIMEOUT', raising=False)
        assert db.connect_timeout_seconds() == 10

    def test_configure_timeout(self, monkeypatch):
        monkeypatch.setenv('DATABASE_CONNECT_TIMEOUT', '30')
        assert db.connect_timeout_seconds() == 30

    def test_non_numeric_rejected(self, monkeypatch):
        monkeypatch.setenv('DATABASE_CONNECT_TIMEOUT', 'soon')
        with pytest.raises(ValueError, match='DATABASE_CONNECT_TIMEOUT'):
            db.connect_timeout_seconds()

    def test_non_positive_rejected(self, monkeypatch):
        monkeypatch.setenv('DATABASE_CONNECT_TIMEOUT', '0')
        with pytest.raises(ValueError, match='DATABASE_CONNECT_TIMEOUT'):
            db.connect_timeout_seconds()


class TestConnectKwargs:
    def test_read_only_session_characteristics_are_applied(self, monkeypatch):
        _set_env(monkeypatch)
        kwargs = db.connect_kwargs()
        assert kwargs['options'] == '-c default_transaction_read_only=on'

    def test_sslmode_and_connect_timeout_are_always_sent(self, monkeypatch):
        _set_env(monkeypatch)
        kwargs = db.connect_kwargs()
        assert kwargs['sslmode'] == 'verify-full'
        assert kwargs['connect_timeout'] == 10

    def test_missing_required_env_fails_closed(self, monkeypatch):
        for name in ('DATABASE_HOST', 'DATABASE_NAME', 'DATABASE_USER'):
            monkeypatch.delenv(name, raising=False)
        with pytest.raises(ValueError, match='DATABASE_HOST'):
            db.connect_kwargs()

    def test_sslrootcert_is_optional(self, monkeypatch):
        _set_env(monkeypatch)
        monkeypatch.delenv('DATABASE_SSLROOTCERT', raising=False)
        assert 'sslrootcert' not in db.connect_kwargs()

        monkeypatch.setenv('DATABASE_SSLROOTCERT', '/etc/ssl/rds-bundle.pem')
        assert db.connect_kwargs()['sslrootcert'] == '/etc/ssl/rds-bundle.pem'


class TestConnection:
    def test_connection_passes_kwargs_to_psycopg2(self, monkeypatch):
        _set_env(monkeypatch)
        with mock.patch.object(psycopg2, 'connect') as connect:
            db.connect()
        kwargs = connect.call_args.kwargs
        assert kwargs['sslmode'] == 'verify-full'
        assert kwargs['connect_timeout'] == 10
        assert kwargs['options'] == '-c default_transaction_read_only=on'
        assert kwargs['host'] == 'db.example.internal'
        assert kwargs['dbname'] == 'streetlives'
        assert kwargs['user'] == 'analytics'

    def test_context_manager_rolls_back_and_closes(self, monkeypatch):
        _set_env(monkeypatch)
        conn = mock.MagicMock(name='connection')
        with mock.patch.object(psycopg2, 'connect', return_value=conn):
            with db.connection() as c:
                assert c is conn
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()

    def test_context_manager_closes_after_error(self, monkeypatch):
        _set_env(monkeypatch)
        conn = mock.MagicMock(name='connection')
        with mock.patch.object(psycopg2, 'connect', return_value=conn):
            with pytest.raises(RuntimeError):
                with db.connection():
                    raise RuntimeError('boom')
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()

    def test_context_manager_cleanup_failure_does_not_mask_original(self, monkeypatch):
        _set_env(monkeypatch)
        conn = mock.MagicMock(name='connection')
        conn.rollback.side_effect = Exception('rollback failed')
        with mock.patch.object(psycopg2, 'connect', return_value=conn):
            with pytest.raises(RuntimeError, match='boom'):
                with db.connection():
                    raise RuntimeError('boom')
        conn.close.assert_called_once()
