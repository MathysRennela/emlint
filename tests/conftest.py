# conftest.py — pytest session configuration.
# Shared test helpers live in tests/helpers.py.

from __future__ import annotations

from hypothesis import settings

# Hypothesis profiles. The default profile is Hypothesis's own (100 examples).
# CI can opt into a deeper search with HYPOTHESIS_PROFILE=ci. Tests that pin
# their own @settings(...) (e.g. the fuzz suite) are unaffected by profiles.
settings.register_profile("ci", max_examples=400)
