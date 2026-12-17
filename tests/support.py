"""Load the production protocol without installing or starting Home Assistant."""

from pathlib import Path
import sys
from types import ModuleType

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "electrolux_etv16"
package = ModuleType("local_etv_test")
package.__path__ = [str(COMPONENT)]
sys.modules[package.__name__] = package

from local_etv_test import client, protocol  # noqa: E402
