"""Tests for main.py: health, auth coverage, no import-time DB connection.

These tests mock db.py's connection helper and ga4.py's fetch functions;
nothing here talks to Postgres or Google.
"""
import base64
import importlib
import sys
from unittest import mock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def auth_env(monkeypatch):
    monkeypatch.setenv('API_USERNAME', 'streetlives')
    monkeypatch.setenv('API_PASSWORD', 's3cret')


@pytest.fixture
def client():
    import main
    return TestClient(main.app, raise_server_exceptions=False)


def basic_auth_header(username='streetlives', password='s3cret'):
    token = base64.b64encode(f'{username}:{password}'.encode()).decode()
    return {'Authorization': f'Basic {token}'}


class TestNoImportTimeConnection:
    @pytest.fixture
    def fresh_main_modules(self):
        """Import main/db fresh in the test; restore sys.modules exactly.

        monkeypatch.delitem's undo only restores keys that existed before,
        and 'main' has typically never been imported when these tests run
        (though another test module's collection may already have imported
        'db'). Deleting both and re-importing then leaves the fresh 'main'
        in sys.modules bound to a fresh 'db' module object that the undo of
        the 'db' deletion replaces - so a later `import main` uses functions
        from a `db` object that mock.patch('db.connect') no longer patches,
        and every DB-backed test after that hits a real psycopg2.connect.
        Save both entries up front and restore them (dropping the ones that
        were absent) so the whole suite sees one consistent `db` module.
        """
        saved = {name: sys.modules.get(name) for name in ('main', 'db')}
        for name in ('main', 'db'):
            sys.modules.pop(name, None)
        yield
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def test_importing_main_does_not_open_a_db_connection(
        self, monkeypatch, fresh_main_modules
    ):
        """The old main.py connected at import; that must stay gone."""
        # Patch psycopg2.connect before a fresh import of main.
        with mock.patch('psycopg2.connect') as connect:
            importlib.import_module('main')
        connect.assert_not_called()

    def test_importing_main_does_not_create_a_socket(
        self, monkeypatch, fresh_main_modules
    ):
        """No DB connection means no socket at import time."""
        import socket

        opened = []
        real_socket = socket.socket

        def spy_socket(*args, **kwargs):
            opened.append(args)
            return real_socket(*args, **kwargs)

        with mock.patch('socket.socket', side_effect=spy_socket):
            importlib.import_module('main')
        assert opened == []


class TestHealthz:
    def test_healthz_returns_200_without_credentials(self, client):
        response = client.get('/healthz')
        assert response.status_code == 200
        assert response.json() == {'status': 'ok'}

    def test_healthz_does_not_touch_the_database_or_google(self, client):
        with mock.patch('db.connect') as connect, \
                mock.patch('ga4._client') as ga_client:
            response = client.get('/healthz')
        assert response.status_code == 200
        connect.assert_not_called()
        ga_client.assert_not_called()


class TestAuthCoverage:
    def test_analytics_route_returns_401_without_credentials(self, client, auth_env):
        response = client.get(
            '/geojson-geometries',
            params={'geometry_type': 'neighborhood'},
        )
        assert response.status_code == 401
        assert response.headers['www-authenticate'] == 'Basic'

    def test_analytics_route_returns_401_with_wrong_password(self, client, auth_env):
        response = client.get(
            '/geojson-geometries',
            params={'geometry_type': 'neighborhood'},
            headers=basic_auth_header(password='wrong'),
        )
        assert response.status_code == 401

    @pytest.mark.parametrize('path', [
        '/',
        '/heatmap.html',
        '/correlate-geolocation-and-location-details.html',
        '/geolocation-service-categories.html',
        '/search-terms.html',
        '/docs',
        '/redoc',
        '/openapi.json',
    ])
    def test_static_pages_and_docs_are_protected(self, client, auth_env, path):
        response = client.get(path)
        assert response.status_code == 401, path

    @pytest.mark.parametrize('path', [
        '/',
        '/heatmap.html',
    ])
    def test_static_pages_load_with_credentials(self, client, auth_env, path):
        response = client.get(path, headers=basic_auth_header())
        assert response.status_code == 200, path


class TestAnalyticsRoutes:
    def test_geojson_geometries_with_mocked_db(self, client, auth_env):
        conn = mock.MagicMock(name='connection')
        cursor = mock.MagicMock(name='cursor')
        conn.__enter__.return_value = conn
        conn.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchall.return_value = [
            ('Harlem', 'Manhattan', {'type': 'Polygon'}),
            ('Chelsea', 'Manhattan', {'type': 'Polygon'}),
        ]
        with mock.patch('db.connect', return_value=conn):
            response = client.get(
                '/geojson-geometries',
                params={'geometry_type': 'neighborhood'},
                headers=basic_auth_header(),
            )
        assert response.status_code == 200
        body = response.json()
        assert body['type'] == 'FeatureCollection'
        assert [f['properties']['id'] for f in body['features']] == ['Harlem', 'Chelsea']
        assert body['features'][0]['geometry'] == {'type': 'Polygon'}

    def test_search_terms_with_mocked_ga(self, client, auth_env):
        ga_report = [
            {'pagePathPlusQueryString': '/food?search=soup', 'totalUsers': 3},
            {'pagePathPlusQueryString': '/food?search=soup', 'totalUsers': 2},
            {'pagePathPlusQueryString': '/locations/abc?search=shower', 'totalUsers': 1},
            {'pagePathPlusQueryString': '/food', 'totalUsers': 99},
        ]
        with mock.patch('main.fetch_total_users_for_page_path', return_value=ga_report):
            response = client.get(
                '/search-terms',
                params={'start_date': '2026-01-01', 'end_date': '2026-01-31'},
                headers=basic_auth_header(),
            )
        assert response.status_code == 200
        assert response.json() == {'soup': 5, 'shower': 1}

    def test_sankey_returns_empties_when_ga_is_empty(self, client, auth_env):
        with mock.patch(
            'main.fetch_geolocation_events_from_ga4', return_value=[]
        ):
            response = client.get(
                '/sankey',
                params={
                    'start_date': '2026-01-01',
                    'end_date': '2026-01-31',
                    'geolocation_geometry_type': 'neighborhood',
                    'location_details_geometry_type': 'neighborhood',
                },
                headers=basic_auth_header(),
            )
        assert response.status_code == 200
        assert response.json() == {
            'geolocationLookup': {},
            'locationDetailsLookup': {},
        }

    def test_geolocation_route_does_not_write_csv(self, client, auth_env, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        ga_report = [{
            'neighborhood': 'Harlem',
            'pathname': '/locations/harlem-shelter',
            'community': 1,
            'congressional': 13,
            'school': 5,
            'state_assembly_district': 68,
            'state_senate_district': 30,
            'city_council_district': 9,
            'numGeolocationEvents': 2.0,
            'previousParamsRoute': '/food',
        }]
        conn = mock.MagicMock(name='connection')
        cursor = mock.MagicMock(name='cursor')
        conn.__enter__.return_value = conn
        conn.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchall.return_value = []
        with mock.patch('db.connect', return_value=conn), \
                mock.patch('main.fetch_geolocation_events_from_ga4', return_value=ga_report):
            response = client.get(
                '/geolocation-service-category-analytics',
                params={
                    'start_date': '2026-01-01',
                    'end_date': '2026-01-31',
                    'geometry_type': 'neighborhood',
                },
                headers=basic_auth_header(),
            )
        assert response.status_code == 200
        assert list(tmp_path.iterdir()) == [], 'route must not write files to the working dir'
