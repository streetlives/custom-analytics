import datetime
import json
import os

from google.analytics.data_v1beta import BetaAnalyticsDataClient
from google.analytics.data_v1beta.types import (
    DateRange,
    Dimension,
    Metric,
    RunReportRequest,
)

# The YourPeer GA4 property. Set GA4_PROPERTY_ID to report on a different
# property; unset, behavior is exactly what it was before this variable
# existed (the hardcoded id below).
DEFAULT_GA4_PROPERTY_ID = '403148122'


def property_id():
    return os.environ.get('GA4_PROPERTY_ID') or DEFAULT_GA4_PROPERTY_ID


def parse_int(value):
    return None if value == '(not set)' or value == '' else int(value)


def parse_str(value):
    return None if value == '(not set)' or value == '' else value


def _credentials():
    """Service-account credentials from GCP_CREDENTIALS, in memory only.

    GCP_CREDENTIALS holds the service-account JSON. It is parsed straight
    into google.oauth2.service_account.Credentials and never touches disk:
    nothing is written to credentials.json and GOOGLE_APPLICATION_CREDENTIALS
    is never set. Unset, returns None so the client falls back to Application
    Default Credentials (the container's attached role).
    """
    from google.oauth2.service_account import Credentials

    credentials_json = os.environ.get('GCP_CREDENTIALS')
    if not credentials_json:
        return None
    return Credentials.from_service_account_info(json.loads(credentials_json))


def _client():
    return BetaAnalyticsDataClient(credentials=_credentials())


def fetch_total_users_for_page_path(
    start_date: datetime.date,
    end_date: datetime.date,
    dimension="pagePath",
):
    """Runs a simple report on a Google Analytics 4 property."""
    # Using a default constructor instructs the client to use the credentials
    # specified in GOOGLE_APPLICATION_CREDENTIALS environment variable.
    client = _client()

    request = RunReportRequest(
        property=f"properties/{property_id()}",
        dimensions=[
            Dimension(name=dimension),  # Fetch the pagePath dimension
        ],
        metrics=[
            Metric(name="totalUsers"),
        ],
        date_ranges=[DateRange(start_date=str(start_date), end_date=str(end_date))],
    )
    response = client.run_report(request)

    return [{
        dimension: row.dimension_values[0].value,
        "totalUsers": int(row.metric_values[0].value),
    } for row in response.rows]


def fetch_geolocation_events_from_ga4(
    start_date: datetime.date,
    end_date: datetime.date,
    with_previous_params_route=False,
):
    """Runs a simple report on a Google Analytics 4 property."""
    # Using a default constructor instructs the client to use the credentials
    # specified in GOOGLE_APPLICATION_CREDENTIALS environment variable.
    client = _client()

    request = RunReportRequest(
        property=f"properties/{property_id()}",
        dimensions=[
            Dimension(name="customEvent:neighborhood"),
            Dimension(name="customEvent:pathname"),
            Dimension(name="customEvent:communityDistrict"),
            Dimension(name="customEvent:congressionalDistrict"),
            Dimension(name="customEvent:schoolDistrict"),
            Dimension(name="customEvent:state_assembly_district"),
            Dimension(name="customEvent:state_senate_district"),
            # Dimension(name="customEvent:municipal_court_district"),
            Dimension(name="customEvent:city_council_district"),
        ] + ([
            Dimension(name="customEvent:previousParamsRoute"),
        ] if with_previous_params_route else []),
        metrics=[
            Metric(name="keyEvents:geolocation"),
        ],
        date_ranges=[DateRange(start_date=str(start_date), end_date=str(end_date))],
    )
    response = client.run_report(request)

    return [{
        "neighborhood": parse_str(row.dimension_values[0].value),
        "pathname": parse_str(row.dimension_values[1].value),
        "community": parse_int(row.dimension_values[2].value),
        "congressional": parse_int(row.dimension_values[3].value),
        "school": parse_int(row.dimension_values[4].value),
        "state_assembly_district": parse_int(row.dimension_values[5].value),
        "state_senate_district": parse_int(row.dimension_values[6].value),
        # "municipal_court_district": parse_int(row.dimension_values[7].value),
        "city_council_district": parse_int(row.dimension_values[7].value),
        "numGeolocationEvents": float(row.metric_values[0].value),
        **({"previousParamsRoute": parse_str(row.dimension_values[8].value)} if with_previous_params_route else {})
    } for row in response.rows]


if __name__ == '__main__':
    from datetime import date
    from pprint import pprint
    results = fetch_geolocation_events_from_ga4(date(2024, 9, 12), date(2024, 10, 2))
    pprint(tuple(sorted(results, key=lambda x: x['numGeolocationEvents'])))
