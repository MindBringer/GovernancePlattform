"""Build the Azure read and validation service archive without tenant configuration."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[3]
MODULES = (
    "amazon_layout.py", "portal_extract.py", "portal_function.py", "portal_inventory.py", "portal_review.py",
    "invoice.py", "proposal_packet.py", "graph_read.py", "entra_membership.py",
)
BOOTSTRAP = """from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent / "powerplatform/flows/it_cost_c2"))
from portal_function import app
"""


def package(output):
    with ZipFile(output, "w", ZIP_DEFLATED) as bundle:
        runtime_files = {
            "function_app.py": BOOTSTRAP,
            "host.json": '{"version":"2.0","functionTimeout":"00:03:00"}',
            "requirements.txt": Path(__file__).with_name("portal-requirements.txt").read_text(),
        }
        for name, contents in runtime_files.items():
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            bundle.writestr(entry, contents, compress_type=ZIP_DEFLATED)
        for name in ("it-cost-review.yaml", "it-cost-c2.yaml"):
            bundle.write(ROOT / "architecture" / name, f"architecture/{name}")
        for module in MODULES:
            bundle.write(Path(__file__).with_name(module), f"powerplatform/flows/it_cost_c2/{module}")


if __name__ == "__main__":
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("output", type=Path)
    package(command.parse_args().output)
