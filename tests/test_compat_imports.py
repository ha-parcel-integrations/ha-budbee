"""The import paths from before the account source must keep resolving.

`api.py`, `coordinator.py` and `parcels.py` at package root became re-export
modules when the sources split into `tracking/` and `account/`. Nothing in this
repo imports them any more, so only a test notices if a rename breaks a user's
automation or an external import.
"""

from custom_components.budbee import api, coordinator, parcels
from custom_components.budbee.tracking import (
    api as tracking_api,
    coordinator as tracking_coordinator,
    parcels as tracking_parcels,
)


def test_root_api_module_re_exports_the_tracking_client():
    assert api.BudbeeApiClient is tracking_api.BudbeeApiClient
    assert api.BudbeeApiError is tracking_api.BudbeeApiError
    assert api.__name__ == "custom_components.budbee.api"


def test_root_coordinator_module_re_exports_the_tracking_coordinator():
    assert coordinator.BudbeeCoordinator is tracking_coordinator.BudbeeCoordinator


def test_root_parcels_module_re_exports_the_tracking_normaliser():
    assert parcels.normalize_parcel is tracking_parcels.normalize_parcel
    assert parcels.map_parcel_status is tracking_parcels.map_parcel_status
