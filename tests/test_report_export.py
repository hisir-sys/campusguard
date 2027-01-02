# Copyright (c) 2026 Retra. All rights reserved. Proprietary and confidential; see LICENSE.
from campusguard.storage import _csv_safe


def test_report_cells_cannot_become_spreadsheet_formulas():
    assert _csv_safe('=HYPERLINK("http://x")') == "'=HYPERLINK(\"http://x\")"
    assert _csv_safe("@cmd") == "'@cmd"
    assert _csv_safe("Gate 2") == "Gate 2"
    assert _csv_safe(3) == 3
