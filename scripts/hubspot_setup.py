"""Prepares a HubSpot test account. `discover` only reads."""

import argparse
import json

from app.config import get_settings
from app.crm.base import CRMError
from app.crm.hubspot import HubSpotCRM


def discover(crm: HubSpotCRM) -> None:
    details = crm.account_details()
    print(f"account {details['portalId']}  type {details['accountType']}")
    for pipeline in crm.pipelines():
        print(f"\npipeline  id={pipeline['id']}  label={pipeline['label']}")
        for stage in sorted(pipeline["stages"], key=lambda s: s["displayOrder"]):
            print(f"  stage   id={stage['id']}  label={stage['label']}")
    print("\nSet HUBSPOT_PIPELINE_ID and HUBSPOT_STAGE_MAP in .env, for example:")
    print(
        "HUBSPOT_STAGE_MAP="
        + json.dumps(dict.fromkeys(["new", "demo_scheduled", "proposal", "won", "lost"], "<id>"))
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["discover", "create-properties"])
    action = parser.parse_args().action
    try:
        crm = HubSpotCRM.from_settings(get_settings())
        if action == "discover":
            discover(crm)
        else:
            for name, outcome in crm.create_unique_properties().items():
                print(f"{name}: {outcome}")
    except CRMError as exc:
        raise SystemExit(f"stopped: {exc}") from None


if __name__ == "__main__":
    main()
