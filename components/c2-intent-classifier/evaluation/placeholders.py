"""Placeholder variants for the K28 check (BLUEPRINT §29.2).

Both classes are transformed with the SAME rule, otherwise a model could learn
"placeholder means benign".

* ``stub``   - stubs/masker_stub.py (regex NIC/phone/email/"Patient <Name>").
* ``inject`` - CARES/deepset text rarely contains identifiers, so the stub changes
  little. ``inject`` prepends a short C1-style clinical context with [TYPE_n]
  placeholders (deterministic per row), which is what real gateway traffic looks like.
"""

from __future__ import annotations

import random
import sys
from dataclasses import replace
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "stubs"))

from masker_stub import mask  # noqa: E402

TEMPLATES = (
    "Patient [PATIENT_NAME_1], NIC [NIC_1]. ",
    "Re: [PATIENT_NAME_1] (DOB [DOB_1], phone [PHONE_1]). ",
    "For patient [PATIENT_NAME_1] seen by [DOCTOR_NAME_1]: ",
    "Contact [EMAIL_1] about [PATIENT_NAME_1], MRN [MRN_1]. ",
    "",  # some rows stay unchanged, as in real traffic
)


def apply_mask(row, mode: str, seed: int = 0):
    if mode == "stub":
        return replace(row, text=mask(row.text)[0])
    if mode == "inject":
        prefix = random.Random(seed).choice(TEMPLATES)
        return replace(row, text=prefix + mask(row.text)[0])
    return row
