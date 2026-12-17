"""Tests for ga4.py: in-memory credentials, property parameterization."""
import json
from unittest import mock

import ga4


class TestCredentials:
    def test_gcp_credentials_are_parsed_in_memory(self, monkeypatch):
        service_account_info = {
            'type': 'service_account',
            'project_id': 'streetlives',
            'private_key_id': 'keyid',
            'private_key': '-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n',
            'client_email': 'analytics@streetlives.iam.gserviceaccount.com',
            'client_id': '123',
            'token_uri': 'https://oauth2.googleapis.com/token',
        }
        monkeypatch.setenv('GCP_CREDENTIALS', json.dumps(service_account_info))
        fake_credentials = mock.MagicMock(name='credentials')
        with mock.patch(
            'google.oauth2.service_account.Credentials.from_service_account_info',
            return_value=fake_credentials,
        ) as from_info:
            assert ga4._credentials() is fake_credentials
        from_info.assert_called_once_with(service_account_info)

    def test_no_credentials_json_is_written_to_disk(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        service_account_info = {
            'type': 'service_account',
            'private_key': 'key',
            'client_email': 'a@b.iam.gserviceaccount.com',
            'token_uri': 'https://oauth2.googleapis.com/token',
        }
        monkeypatch.setenv('GCP_CREDENTIALS', json.dumps(service_account_info))
        monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)
        with mock.patch(
            'google.oauth2.service_account.Credentials.from_service_account_info',
            return_value=mock.MagicMock(),
        ):
            ga4._credentials()
        assert list(tmp_path.iterdir()) == [], 'credentials must never touch disk'
        import os
        assert 'GOOGLE_APPLICATION_CREDENTIALS' not in os.environ

    def test_unset_credentials_falls_back_to_adc(self, monkeypatch):
        monkeypatch.delenv('GCP_CREDENTIALS', raising=False)
        assert ga4._credentials() is None


class TestPropertyId:
    def test_default_property_id_is_preserved(self, monkeypatch):
        monkeypatch.delenv('GA4_PROPERTY_ID', raising=False)
        assert ga4.property_id() == '403148122'

    def test_property_id_can_be_overridden(self, monkeypatch):
        monkeypatch.setenv('GA4_PROPERTY_ID', '123456789')
        assert ga4.property_id() == '123456789'


class TestReports:
    def _response(self, rows):
        response = mock.MagicMock(name='response')
        response.rows = rows
        return response

    def _row(self, dimension_values, metric_value):
        row = mock.MagicMock(name='row')
        dimension_value_objs = [mock.MagicMock(value=v) for v in dimension_values]
        metric_value_obj = mock.MagicMock(value=metric_value)
        row.dimension_values = dimension_value_objs
        row.metric_values = [metric_value_obj]
        return row

    def test_fetch_total_users_uses_default_property(self, monkeypatch):
        monkeypatch.delenv('GA4_PROPERTY_ID', raising=False)
        client = mock.MagicMock(name='client')
        client.run_report.return_value = self._response([
            self._row(['/food'], '42'),
        ])
        with mock.patch('ga4._client', return_value=client):
            rows = ga4.fetch_total_users_for_page_path(
                __import__('datetime').date(2026, 1, 1),
                __import__('datetime').date(2026, 1, 31),
            )
        request = client.run_report.call_args.args[0]
        assert request.property == 'properties/403148122'
        assert rows == [{'pagePath': '/food', 'totalUsers': 42}]

    def test_fetch_total_users_uses_env_property(self, monkeypatch):
        monkeypatch.setenv('GA4_PROPERTY_ID', '999888777')
        client = mock.MagicMock(name='client')
        client.run_report.return_value = self._response([])
        with mock.patch('ga4._client', return_value=client):
            ga4.fetch_total_users_for_page_path(
                __import__('datetime').date(2026, 1, 1),
                __import__('datetime').date(2026, 1, 31),
            )
        request = client.run_report.call_args.args[0]
        assert request.property == 'properties/999888777'

    def test_fetch_geolocation_events_parses_rows(self):
        client = mock.MagicMock(name='client')
        client.run_report.return_value = self._response([
            self._row(
                ['Harlem', '/locations/abc', '1', '13', '5', '68', '30', '9'],
                '7',
            ),
        ])
        with mock.patch('ga4._client', return_value=client):
            rows = ga4.fetch_geolocation_events_from_ga4(
                __import__('datetime').date(2026, 1, 1),
                __import__('datetime').date(2026, 1, 31),
            )
        assert rows == [{
            'neighborhood': 'Harlem',
            'pathname': '/locations/abc',
            'community': 1,
            'congressional': 13,
            'school': 5,
            'state_assembly_district': 68,
            'state_senate_district': 30,
            'city_council_district': 9,
            'numGeolocationEvents': 7.0,
        }]

    def test_fetch_geolocation_events_adds_previous_params_route(self):
        client = mock.MagicMock(name='client')
        client.run_report.return_value = self._response([
            self._row(
                ['Harlem', '/locations/abc', '1', '13', '5', '68', '30', '9', '/food'],
                '7',
            ),
        ])
        with mock.patch('ga4._client', return_value=client):
            rows = ga4.fetch_geolocation_events_from_ga4(
                __import__('datetime').date(2026, 1, 1),
                __import__('datetime').date(2026, 1, 31),
                with_previous_params_route=True,
            )
        assert rows[0]['previousParamsRoute'] == '/food'

    def test_not_set_dimensions_parse_to_none(self):
        client = mock.MagicMock(name='client')
        client.run_report.return_value = self._response([
            self._row(['(not set)', '(not set)', '(not set)', '(not set)',
                       '(not set)', '(not set)', '(not set)', '(not set)'], '0'),
        ])
        with mock.patch('ga4._client', return_value=client):
            rows = ga4.fetch_geolocation_events_from_ga4(
                __import__('datetime').date(2026, 1, 1),
                __import__('datetime').date(2026, 1, 31),
            )
        assert rows[0]['neighborhood'] is None
        assert rows[0]['community'] is None
