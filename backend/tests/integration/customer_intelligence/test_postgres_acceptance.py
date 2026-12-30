"""Collect the same 61 cases with the committed PostgreSQL analysis fixture."""

from tests.unit.customer_intelligence.test_independent_acceptance import (  # noqa: F401
    test_budget_replacement_with_both_amounts,
    test_city_correction,
    test_consent_sequence,
    test_duplicate_delivery,
    test_event,
    test_fact,
    test_invalid_citation,
    test_invalid_claim,
    test_malformed,
    test_partial_valid,
    test_repeated_atom,
    test_replace_transcript,
    test_reversal,
    test_stale_voice_replay,
    test_two_requests_in_one_turn,
    test_untrusted_decisions,
    test_vehicle_sequence,
)
