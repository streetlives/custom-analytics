"""Postgres connections for the analytics service and the snapshot CLI.

Every connection opened here is verified TLS (sslmode=verify-full) and
read-only for the whole session, and nothing in this module connects at
import time: a connection exists only inside db.connection(), which closes
it when the block ends.

Configuration comes from the same DATABASE_* environment names the current
Heroku deployment uses, so the Fargate task definition can set them
unchanged: DATABASE_HOST / DATABASE_NAME / DATABASE_USER / DATABASE_PASSWORD
/ DATABASE_PORT.

TLS policy: libpq's sslmode ladder is disable < allow < prefer < require <
verify-ca < verify-full. verify-full is the only acceptable setting here -
it is the only mode that verifies both the certificate chain and the
hostname - so DATABASE_SSLMODE may only be set to 'verify-full' (checked
case-insensitively). Any weaker value raises at connect time: a
misconfigured task fails loudly instead of silently downgrading to
unverified TLS.

DATABASE_SSLROOTCERT optionally points libpq at a CA bundle file for
endpoints whose roots are not in the system store (for example an RDS
instance endpoint signed by Amazon's private RDS CA). libpq REPLACES the
system trust store with that file, so leave it unset for RDS Proxy
endpoints, which present public ACM certificates the system store already
trusts. Verification is never weakened by setting it: sslmode stays
verify-full either way.
"""
import logging
import os
from contextlib import contextmanager

import psycopg2

logger = logging.getLogger(__name__)

# Fail fast instead of hanging when the database endpoint is unreachable or
# the network path from the private subnet is broken.
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10

DEFAULT_SSLMODE = 'verify-full'

# verify-full is the strongest libpq sslmode, so the environment override
# exists to *catch* weakening, not to enable it: the only accepted value is
# the default itself.
ACCEPTED_SSLMODES = frozenset({DEFAULT_SSLMODE})

# Applied through libpq's `options` (the connection's startup packet), so
# every transaction on the connection is read-only server-side without an
# extra SET round-trip. Equivalent to `SET default_transaction_read_only=on`.
DEFAULT_SESSION_CHARACTERISTICS = '-c default_transaction_read_only=on'

_REQUIRED_ENV_VARS = ('DATABASE_HOST', 'DATABASE_NAME', 'DATABASE_USER')


def sslmode():
    """The configured sslmode: verify-full, or a ValueError."""
    configured = (os.environ.get('DATABASE_SSLMODE') or '').strip().lower()
    if not configured:
        return DEFAULT_SSLMODE
    if configured not in ACCEPTED_SSLMODES:
        raise ValueError(
            'DATABASE_SSLMODE=%r would weaken TLS verification; only %r is accepted'
            % (configured, DEFAULT_SSLMODE)
        )
    return configured


def connect_timeout_seconds():
    raw = os.environ.get(
        'DATABASE_CONNECT_TIMEOUT', str(DEFAULT_CONNECT_TIMEOUT_SECONDS)
    )
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(
            'DATABASE_CONNECT_TIMEOUT must be a number of seconds, got %r' % raw
        ) from None
    if value <= 0:
        raise ValueError(
            'DATABASE_CONNECT_TIMEOUT must be positive, got %r' % raw
        )
    return value


def connect_kwargs():
    missing = [name for name in _REQUIRED_ENV_VARS if not os.environ.get(name)]
    if missing:
        raise ValueError(
            'Missing required database configuration: %s' % ', '.join(missing)
        )
    kwargs = {
        'dbname': os.environ.get('DATABASE_NAME'),
        'user': os.environ.get('DATABASE_USER'),
        'password': os.environ.get('DATABASE_PASSWORD'),
        'host': os.environ.get('DATABASE_HOST'),
        'port': os.environ.get('DATABASE_PORT'),
        'sslmode': sslmode(),
        'connect_timeout': connect_timeout_seconds(),
        'options': DEFAULT_SESSION_CHARACTERISTICS,
    }
    root_cert = os.environ.get('DATABASE_SSLROOTCERT')
    if root_cert:
        kwargs['sslrootcert'] = root_cert
    return kwargs


def connect():
    """Open one verified-TLS, read-only connection.

    Callers should prefer connection(), which guarantees the connection is
    closed again.
    """
    return psycopg2.connect(**connect_kwargs())


@contextmanager
def connection():
    """Yield a connection; roll back and close it however the block ends.

    The rollback is hygiene for a read-only session (there is nothing to
    commit), and it makes the "connection ends with the request" lifecycle
    explicit. Cleanup never masks the original failure.
    """
    conn = connect()
    try:
        yield conn
    finally:
        try:
            conn.rollback()
        except Exception:
            logger.debug('Rollback during connection cleanup failed', exc_info=True)
        conn.close()
