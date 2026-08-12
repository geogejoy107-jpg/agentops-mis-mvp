"""Explicitly non-official test/reference fixtures."""

from __future__ import annotations

from .models import CareerProfile


def reference_profile() -> CareerProfile:
    return CareerProfile(
        profile_id="bdci_2026_career",
        version="1.0.0",
        simulator_mode="reference",
        simulator_version="career-reference-simulator/1.0.0",
    )


def create_reference_fixture():
    return reference_profile
