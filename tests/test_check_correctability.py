"""Tests for check_correctability.

check_correctability flags every syndrome (detector set) that is produced by
mechanisms with *different* observable sets.  When the decoder sees such a
syndrome it cannot determine the unique logical correction to apply.

The check must NOT flag:
  - mechanisms that share both detectors and observables (degenerate / duplicate
    errors — that is check_duplicates's job)
  - syndromes that appear with only one distinct observable set, regardless of
    how many mechanisms produce them
"""

from __future__ import annotations

from hypothesis import given
import hypothesis.strategies as st

import emlint.checks.signatures as signatures_module
from emlint.checks import check_correctability
from emlint.checks._common import _MAX_SHOWN
from emlint.model import ErrorMechanism, ErrorModel, RepeatBlock
from helpers import _mech, _model, assert_failed

# ---------------------------------------------------------------------------
# Passing cases
# ---------------------------------------------------------------------------


def test_empty_model_passes():
    model = ErrorModel(detectors=set(), observables=set(), error_mechanisms=[])
    result = check_correctability(model)
    assert result.passed
    assert result.name == "correctability"
    assert result.severity == "warning"
    assert result.counter_example is None


def test_single_mechanism_passes():
    m = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    result = check_correctability(_model(m))
    assert result.passed


def test_different_syndromes_different_observables_passes():
    """D0→L0 and D1→L1 have disjoint syndromes — no ambiguity."""
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({1}), observables=frozenset({1}))
    result = check_correctability(_model(m0, m1))
    assert result.passed


def test_same_syndrome_same_observables_passes():
    """Two mechanisms with identical (detectors, observables) are degenerate —
    check_duplicates handles them; correctability must ignore them."""
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.2, detectors=frozenset({0}), observables=frozenset({0}))
    result = check_correctability(_model(m0, m1))
    assert result.passed


def test_decomposed_union_signature_conflict_detected():
    """A decomposed mechanism whose components share detectors consumes as the
    union of component detector sets: `D0 L0 ^ D0` consumes as ({D0},{L0}),
    not the XOR-folded ({}, {L0}). A plain ({D0},{}) mechanism therefore
    conflicts with it under the decoder-facing view."""
    decomposed = ErrorMechanism(
        probability=0.1,
        detectors=frozenset(),  # XOR-folded merged view: D0 cancels itself
        observables=frozenset({0}),
        decomposition_hints=(
            (frozenset({0}), frozenset({0})),
            (frozenset({0}), frozenset()),
        ),
    )
    plain = _mech(0.1, detectors=frozenset({0}))
    result = check_correctability(_model(decomposed, plain))
    assert not result.passed


def test_mixed_conflict_count_uses_all_conflicts_not_only_shown():
    def mixed_pair(detector: int, observable: int):
        decomposed = ErrorMechanism(
            probability=0.1,
            detectors=frozenset(),  # D cancels itself in the XOR fold
            observables=frozenset({observable}),
            decomposition_hints=(
                (frozenset({detector}), frozenset({observable})),
                (frozenset({detector}), frozenset()),
            ),
        )
        return _mech(0.1, frozenset({detector})), decomposed

    m0, m1 = mixed_pair(0, 0)
    m2, m3 = mixed_pair(1, 1)
    model = ErrorModel(
        detectors={0, 1},
        observables={0, 1},
        error_mechanisms=[m0, m1, m2, m3],
    )

    result = assert_failed(check_correctability(model, max_shown=1))

    assert result.counter_example_data["mixed_conflict_count"] == 2
    assert len(result.counter_example_data["conflicts"]) == 1


def test_same_syndrome_same_observables_three_copies_passes():
    mechs = [
        _mech(0.05, detectors=frozenset({0}), observables=frozenset({0}))
        for _ in range(3)
    ]
    result = check_correctability(_model(*mechs))
    assert result.passed


def test_different_syndromes_same_observable_passes():
    """Different syndromes pointing at the same observable is fine."""
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({1}), observables=frozenset({0}))
    result = check_correctability(_model(m0, m1))
    assert result.passed


def test_passing_result_has_no_counter_example():
    m = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    assert check_correctability(_model(m)).counter_example is None


# ---------------------------------------------------------------------------
# Failing cases
# ---------------------------------------------------------------------------


def test_same_syndrome_different_observables_fails():
    """Core case: D0→L0 and D0→L1 share syndrome {D0} but flip different observables."""
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = check_correctability(_model(m0, m1))
    assert not result.passed
    assert result.severity == "warning"


def test_failure_message_explains_the_inherent_distance_two_case():
    """The message says a conflicting pair is a weight-2 undetectable logical,
    so a low-distance code always fires (verdict unchanged)."""
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = assert_failed(check_correctability(_model(m0, m1)))
    assert result.severity == "warning"
    assert "weight-2 undetectable logical" in result.message
    assert "distance is at most 2" in result.message
    assert "D0" in result.counter_example


def test_distance_explanation_states_its_hypothesis():
    """A Stim-parsed distance-3 decomposed DEM fires (union of
    components), so the message must not claim distance <= 2 unconditionally,
    nor that every distance-2 code fires."""
    import stim

    from emlint.frontends import from_stim_dem

    model = from_stim_dem(
        stim.DetectorErrorModel(
            "error(0.1) D0 D1 ^ D1 D2 L0\nerror(0.1) D0 D1 D2\nerror(0.1) D1"
        )
    )
    import itertools

    # Minimum undetectable logical over the folded mechanisms is 3: no pair.
    flat = model.flattened()
    for w in (1, 2):
        for combo in itertools.combinations(flat, w):
            dets: frozenset[int] = frozenset()
            obs: frozenset[int] = frozenset()
            for m in combo:
                dets ^= m.detectors
                obs ^= m.observables
            assert dets or not obs
    result = assert_failed(check_correctability(model))
    assert result.severity == "warning"
    assert "D0" in result.counter_example
    assert "When neither mechanism of a conflicting pair is ^-decomposed" in (
        result.message
    )
    assert "does not by itself bound the distance" in result.message
    assert "a distance-2 code does not always fire here" in result.message
    assert "therefore always fires" not in result.message


def test_same_syndrome_one_with_no_observable_fails():
    """D0 + no observable vs D0 + L0: the syndrome {D0} is ambiguous."""
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset())
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    result = check_correctability(_model(m0, m1))
    assert not result.passed


def test_result_name_and_severity_on_failure():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = check_correctability(_model(m0, m1))
    assert result.name == "correctability"
    assert result.severity == "warning"


def test_failure_counter_example_not_none():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    assert_failed(check_correctability(_model(m0, m1)))


def test_counter_example_contains_detector_label():
    m0 = _mech(0.1, detectors=frozenset({3}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({3}), observables=frozenset({1}))
    result = assert_failed(check_correctability(_model(m0, m1)))
    assert "D3" in result.counter_example


def test_counter_example_contains_both_observable_sets():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    ce = assert_failed(check_correctability(_model(m0, m1))).counter_example
    assert "L0" in ce and "L1" in ce


def test_message_contains_conflict_count():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = check_correctability(_model(m0, m1))
    assert "Found 1 " in result.message


def test_two_independent_conflicts_counted():
    # Syndrome {D0}: L0 vs L1  — conflict 1
    # Syndrome {D1}: L0 vs L2  — conflict 2
    mechs = [
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({0})),
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({1})),
        _mech(0.1, detectors=frozenset({1}), observables=frozenset({0})),
        _mech(0.1, detectors=frozenset({1}), observables=frozenset({2})),
    ]
    result = check_correctability(_model(*mechs))
    assert not result.passed
    assert "Found 2 syndrome(s)" in result.message


def test_clean_syndrome_not_polluting_conflict_count():
    """A third syndrome that is unambiguous must not inflate the conflict count."""
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))  # conflict
    m2 = _mech(0.1, detectors=frozenset({2}), observables=frozenset({2}))  # clean
    result = check_correctability(_model(m0, m1, m2))
    assert not result.passed
    assert "Found 1 " in result.message


def test_empty_syndrome_different_observables_fails():
    """Empty syndrome (frozenset()) with different observables is a conflict."""
    m0 = _mech(0.1, detectors=frozenset(), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset(), observables=frozenset({1}))
    result = check_correctability(_model(m0, m1))
    assert not result.passed
    assert "Found 1 " in result.message


def test_three_distinct_observable_sets_in_conflict():
    """A syndrome mapping to 3+ distinct observable sets must be flagged."""
    mechs = [
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({0})),
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({1})),
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({2})),
    ]
    result = check_correctability(_model(*mechs))
    assert not result.passed
    # All three observable sets should appear in the counter_example
    ce = assert_failed(result).counter_example
    assert "L0" in ce and "L1" in ce and "L2" in ce


def test_observable_variants_rendered_in_deterministic_order():
    """Observable-set variants must render sorted by their sorted-element key.

    Guards the variant ordering (mutants: `key=lambda s: sorted(s)` → `None`),
    which would order frozensets by an arbitrary hash-dependent tiebreak and
    make the counter-example non-deterministic across runs. With variants
    {L1}, {L0, L2}, {L0}: key = sorted elements gives [{L0}, {L0 L2}, {L1}]
    — note this differs from plain `sorted(obs_set)`, which would put {L1}
    before {L0, L2} (1 < [0, 2] elementwise on frozensets' default order).
    """
    mechs = [
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({1})),
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({0, 2})),
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({0})),
    ]
    ce = assert_failed(check_correctability(_model(*mechs))).counter_example
    i_solo_l0 = ce.index("{L0}")
    i_l1 = ce.index("{L1}")
    i_pair = ce.index("{L0 L2}")
    # Expected: {L0}, then {L0 L2}, then {L1}. The distinguishing assertion is
    # {L0 L2} BEFORE {L1}: under the mutant (key=None → default frozenset
    # ordering) {L1} would sort before {L0, L2}.
    assert i_solo_l0 < i_pair < i_l1


# ---------------------------------------------------------------------------
# Truncation
# ---------------------------------------------------------------------------


def test_truncation_message_when_many_conflicts():
    """More than _MAX_SHOWN conflicting syndromes should mention the overflow count."""
    n = _MAX_SHOWN + 3
    mechs = []
    for i in range(n):
        # Each pair shares detector {i} but has different observables
        mechs.append(_mech(0.1, detectors=frozenset({i}), observables=frozenset({0})))
        mechs.append(_mech(0.1, detectors=frozenset({i}), observables=frozenset({1})))
    result = assert_failed(check_correctability(_model(*mechs)))
    assert not result.passed
    assert "more" in result.counter_example


def test_provenance_is_indexed_only_for_rendered_conflicts(monkeypatch):
    """Large conflict sets must not collect provenance for truncated output."""
    n = _MAX_SHOWN + 3
    mechs = []
    for i in range(n):
        mechs.append(_mech(0.1, detectors=frozenset({i}), observables=frozenset({0})))
        mechs.append(_mech(0.1, detectors=frozenset({i}), observables=frozenset({1})))

    captured = []
    original = signatures_module._locate_signature_locations

    def capture(model, signatures, **kwargs):
        captured.append(signatures)
        return original(model, signatures, **kwargs)

    monkeypatch.setattr(signatures_module, "_locate_signature_locations", capture)
    result = assert_failed(check_correctability(_model(*mechs)))

    assert len(captured) == 1
    assert captured[0] == {
        (frozenset({i}), frozenset({observable}))
        for i in range(_MAX_SHOWN)
        for observable in (0, 1)
    }
    assert len(result.counter_example_data["conflicts"]) == _MAX_SHOWN
    assert result.counter_example_data["total_conflicts"] == n
    assert result.counter_example_data["witnesses_truncated"] is True
    assert all(
        conflict["witnesses"] for conflict in result.counter_example_data["conflicts"]
    )


# ---------------------------------------------------------------------------
# Hypothesis: property-based tests
# ---------------------------------------------------------------------------


@given(
    dets=st.frozensets(st.integers(0, 10)),
    obs=st.frozensets(st.integers(0, 5)),
    p1=st.floats(min_value=1e-4, max_value=0.5),
    p2=st.floats(min_value=1e-4, max_value=0.5),
)
def test_same_signature_never_conflicts(dets, obs, p1, p2):
    """Two mechanisms that share (detectors, observables) must never trigger correctability."""
    m0 = _mech(p1, detectors=dets, observables=obs)
    m1 = _mech(p2, detectors=dets, observables=obs)
    assert check_correctability(_model(m0, m1)).passed


@given(
    dets=st.frozensets(st.integers(0, 10)),
    obs=st.frozensets(st.integers(0, 5)),
    p=st.floats(min_value=1e-4, max_value=0.5),
)
def test_single_mechanism_always_passes(dets, obs, p):
    """A single mechanism can never produce an ambiguous syndrome."""
    m = _mech(p, detectors=dets, observables=obs)
    assert check_correctability(_model(m)).passed


@given(
    dets=st.frozensets(st.integers(0, 10)),
    obs=st.frozensets(st.integers(0, 5)),
    p=st.floats(min_value=1e-4, max_value=0.5),
    n=st.integers(min_value=1, max_value=5),
)
def test_n_identical_mechanisms_always_passes(dets, obs, p, n):
    """N copies of the same mechanism share both detectors and observables — never a conflict."""
    mechs = [_mech(p, detectors=dets, observables=obs)] * n
    assert check_correctability(_model(*mechs)).passed


# ---------------------------------------------------------------------------
# counter_example_data
# ---------------------------------------------------------------------------


def test_passing_result_has_no_counter_example_data():
    m = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    result = check_correctability(_model(m))
    assert result.counter_example_data is None


def test_failing_result_has_counter_example_data():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = check_correctability(_model(m0, m1))
    assert result.counter_example_data is not None


def test_counter_example_data_has_conflicts_key():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = assert_failed(check_correctability(_model(m0, m1)))
    data = result.counter_example_data
    assert "conflicts" in data


def test_counter_example_data_conflicts_is_list_of_dicts():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = assert_failed(check_correctability(_model(m0, m1)))
    conflicts = result.counter_example_data["conflicts"]
    assert isinstance(conflicts, list)
    assert all(isinstance(c, dict) for c in conflicts)
    assert all("syndrome" in c and "observable_sets" in c for c in conflicts)


def test_counter_example_data_syndrome_is_sorted_list_of_ints():
    m0 = _mech(0.1, detectors=frozenset({3, 7}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({3, 7}), observables=frozenset({1}))
    result = assert_failed(check_correctability(_model(m0, m1)))
    syndrome = result.counter_example_data["conflicts"][0]["syndrome"]
    assert isinstance(syndrome, list)
    assert all(isinstance(d, int) for d in syndrome)
    assert syndrome == sorted(syndrome)
    assert set(syndrome) == {3, 7}


def test_counter_example_data_observable_sets_is_list_of_lists():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = assert_failed(check_correctability(_model(m0, m1)))
    obs_sets = result.counter_example_data["conflicts"][0]["observable_sets"]
    assert isinstance(obs_sets, list)
    assert all(isinstance(s, list) for s in obs_sets)


def test_counter_example_data_observable_sets_contains_both_conflicting_sets():
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    result = assert_failed(check_correctability(_model(m0, m1)))
    obs_sets = result.counter_example_data["conflicts"][0]["observable_sets"]
    assert [0] in obs_sets
    assert [1] in obs_sets


def test_counter_example_data_contains_rendered_conflicts_and_total_count():
    # Two conflicts: syndrome {D0} and {D1}
    m0 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({0}), observables=frozenset({1}))
    m2 = _mech(0.1, detectors=frozenset({1}), observables=frozenset({0}))
    m3 = _mech(0.1, detectors=frozenset({1}), observables=frozenset({2}))
    result = check_correctability(_model(m0, m1, m2, m3))
    assert result.counter_example_data is not None
    conflicts = result.counter_example_data["conflicts"]
    assert len(conflicts) == 2
    assert result.counter_example_data["total_conflicts"] == 2
    assert result.counter_example_data["witnesses_truncated"] is False
    syndromes = [c["syndrome"] for c in conflicts]
    assert [0] in syndromes
    assert [1] in syndromes


def test_total_conflicts_scales_with_repeat_multiplicity():
    """A conflict inside an isolated REPEAT block recurs once per iteration,
    each at a distinct shifted absolute detector location.

    counter_example_data["total_conflicts"] and the message must report the
    true number of distinct conflicting syndromes across all iterations, not
    just the count found in one representative iteration (regression test
    for undercounting in the cross-scope symbolic fast path).
    """
    from emlint.model import RepeatBlock

    body = (
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({0})),
        _mech(0.1, detectors=frozenset({0}), observables=frozenset({1})),
    )
    block = RepeatBlock(
        body=body, count=3, detector_offset_per_iteration=10, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(30)), observables={0, 1}, error_mechanisms=[block]
    )
    result = assert_failed(check_correctability(model))
    assert result.counter_example_data["total_conflicts"] == 3
    assert "Found 3 syndrome(s)" in result.message
    # Ground truth: flattening confirms 3 distinct conflicting syndromes, one
    # per repeat iteration (D0, D10, D20).
    flattened = model.flattened()
    syndrome_to_observables: dict = {}
    for m in flattened:
        syndrome_to_observables.setdefault(m.detectors, set()).add(m.observables)
    conflicting = [s for s, obs in syndrome_to_observables.items() if len(obs) > 1]
    assert len(conflicting) == 3


def test_repeat_hint_union_collision_across_iterations_conflicts():
    """The symbolic repeat fast path must prove its no-cross-iteration-collision
    guarantee in the decoder-facing consumer-signature space (hint unions), not
    on the raw XOR-folded detector sets.

    Regression test for the false pass where a ``REPEAT 2`` body carries
    ``a = error(0.1) D2 ^ D3 D4 L0`` and ``b = error(0.1) D0 D1 ^ D1 D2 L1``:
    their raw detector sets never coincide across iterations while their
    hint-union signatures collide at syndrome ``{D2, D3, D4}`` with
    conflicting observables, so the multiplicity shortcut dropped the conflict
    and the check passed (exit 0 instead of exit 2).
    """
    a = ErrorMechanism(
        probability=0.1,
        detectors=frozenset({2, 3, 4}),
        observables=frozenset({0}),
        decomposition_hints=(
            (frozenset({2}), frozenset()),
            (frozenset({3, 4}), frozenset({0})),
        ),
    )
    b = ErrorMechanism(
        probability=0.1,
        detectors=frozenset({0, 2}),
        observables=frozenset({1}),
        decomposition_hints=(
            (frozenset({0, 1}), frozenset()),
            (frozenset({1, 2}), frozenset({1})),
        ),
    )
    block = RepeatBlock(
        body=(a, b), count=2, detector_offset_per_iteration=2, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(6)), observables={0, 1}, error_mechanisms=[block]
    )
    result = assert_failed(check_correctability(model))
    assert result.severity == "warning"
    # Ground truth: a@iteration-0 and b@iteration-1 consume the same union
    # syndrome {D2, D3, D4} while flipping {L0} vs {L1}.
    syndromes = [c["syndrome"] for c in result.counter_example_data["conflicts"]]
    assert [2, 3, 4] in syndromes
    # Ground truth from full expansion: the same cross-iteration collision in
    # the union view (component detector sets merged, like sinter consumes).
    flattened = model.flattened()
    union_over_observables: dict = {}
    for m in flattened:
        union_dets = (
            frozenset().union(
                *((cdets or frozenset()) for cdets, _cobs in m.decomposition_hints)
            )
            if m.decomposition_hints
            else m.detectors
        )
        union_over_observables.setdefault(union_dets, set()).add(m.observables)
    conflicting = [d for d, obs in union_over_observables.items() if len(obs) > 1]
    assert frozenset({2, 3, 4}) in conflicting


# ---------------------------------------------------------------------------
# Detector coordinate labels
# ---------------------------------------------------------------------------


def test_conflicting_syndrome_with_coordinates_uses_annotated_label():
    """When detector_coords is populated, conflicts must show 'Dn@(x,y)' in the counter-example."""
    m0 = _mech(0.1, detectors=frozenset({4}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({4}), observables=frozenset({1}))
    model = ErrorModel(
        detectors={4},
        observables={0, 1},
        error_mechanisms=[m0, m1],
        detector_coords={4: (3.0, 1.0)},
    )
    result = assert_failed(check_correctability(model))
    assert not result.passed
    assert "D4@(3,1)" in result.counter_example


def test_conflicting_syndrome_without_coordinates_uses_plain_label():
    """Without detector_coords the counter-example must use the plain 'Dn' format."""
    m0 = _mech(0.1, detectors=frozenset({4}), observables=frozenset({0}))
    m1 = _mech(0.1, detectors=frozenset({4}), observables=frozenset({1}))
    result = assert_failed(check_correctability(_model(m0, m1)))
    assert not result.passed
    assert "D4" in result.counter_example
    assert "@" not in result.counter_example


# ---------------------------------------------------------------------------
# from_stim_dem round-trip
# ---------------------------------------------------------------------------


def test_ambiguous_syndrome_from_stim_dem_fails():
    """Two mechanisms that share a detector but flip different observables must
    fail correctability after parsing a real DEM string via from_stim_dem."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel("error(0.1) D0 L0\nerror(0.1) D0 L1\ndetector D0")
    model = from_stim_dem(dem)
    result = assert_failed(check_correctability(model))
    assert not result.passed
    assert "D0" in result.counter_example


def test_unambiguous_dem_from_stim_dem_passes():
    """Each syndrome maps to exactly one observable set — correctability must pass."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel(
        "error(0.1) D0 L0\nerror(0.1) D1 L1\ndetector D0\ndetector D1"
    )
    model = from_stim_dem(dem)
    assert check_correctability(model).passed


# ---------------------------------------------------------------------------
# Decomposed DEM (^ component XOR semantics)
# ---------------------------------------------------------------------------


def test_decomposed_observable_cancels_no_conflict():
    """error(p) D0 L0 ^ D1 L0: observable frame changes compose by XOR across
    components (firing both flips L0 twice = no flip), so the mechanism's
    observable set stays {} and it does NOT conflict with error(q) D0 D1.
    Detector symptoms, however, merge by union — verified against pymatching,
    which builds one independent boundary edge per component."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel(
        "error(0.001) D0 D1\nerror(0.001) D0 L0 ^ D1 L0\ndetector D0\ndetector D1"
    )
    model = from_stim_dem(dem)
    assert check_correctability(model).passed


def test_decomposed_observable_survives_odd_count():
    """error(p) D0 L0 ^ D1: L0 appears once (odd) so net obs={L0}.
    Only one syndrome→observable mapping — correctability must pass."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel("error(0.001) D0 L0 ^ D1\ndetector D0\ndetector D1")
    model = from_stim_dem(dem)
    assert check_correctability(model).passed


def test_decomposed_three_components_l0_odd_no_conflict():
    """error(p) D0 L0 ^ D1 L0 ^ D2 L0: L0 appears 3 times (odd) → net {L0}.
    Single mechanism, no conflict."""
    import stim
    from emlint.frontends import from_stim_dem

    dem = stim.DetectorErrorModel(
        "error(0.001) D0 L0 ^ D1 L0 ^ D2 L0\ndetector D0\ndetector D1\ndetector D2"
    )
    model = from_stim_dem(dem)
    assert check_correctability(model).passed


# ---------------------------------------------------------------------------
# Witness iteration labeling
# ---------------------------------------------------------------------------


def test_correctability_witness_iteration_defaults_to_zero():
    """A top-level conflicting mechanism (no repeat path) must report iteration
    (0,), not (1,). (Catches the `path or (0,)`→`(1,)` mutant.)"""
    m1 = ErrorMechanism(0.1, frozenset({0}), frozenset({1}))
    m2 = ErrorMechanism(0.1, frozenset({0}), frozenset({2}))
    model = ErrorModel(detectors={0}, observables={1, 2}, error_mechanisms=[m1, m2])
    result = assert_failed(check_correctability(model))
    assert "iteration (0,)" in result.counter_example
    assert "iteration (1,)" not in result.counter_example


def test_correctability_witness_iteration_inside_repeat():
    """A conflict that recurs across repeat iterations must report each actual
    iteration index, not just the default (0,). (Catches the `path or (0,)`→
    `(1,)` mutant that would mislabel top-level witnesses.)"""
    body = (
        ErrorMechanism(0.1, frozenset({0}), frozenset({1})),
        ErrorMechanism(0.1, frozenset({0}), frozenset({2})),
    )
    # stride 0 keeps the detector at {0} in every iteration, so the conflict
    # recurs in iteration 0 AND iteration 1, producing witnesses with both paths.
    block = RepeatBlock(
        body, count=2, detector_offset_per_iteration=0, absolute_start_offset=0
    )
    model = ErrorModel(
        detectors=set(range(5)), observables={1, 2}, error_mechanisms=[block]
    )
    result = assert_failed(check_correctability(model))
    assert "[REPEAT[0] iter 1]" in result.counter_example
    assert "[REPEAT[0] iter 0]" in result.counter_example
