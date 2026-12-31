"""Load the same stdlib-only configuration as the API without booting FastAPI."""

import runpy
from pathlib import Path

_source = Path(__file__).resolve().parents[2] / "backend/app/modules/ads_billing/billing_config.py"
_settings = runpy.run_path(str(_source))
STORE = _settings["STORE"]
ADV = _settings["ADVERTISER"]
