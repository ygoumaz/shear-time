"""Property-based and example tests for row-count verification.

# Feature: fly-io-migration, Property 3: Row-count verification reports exactly the mismatched tables

Validates: Requirements 6.2, 6.3

These tests exercise ``scripts/verification.py``'s public API:

    * ``verify_row_counts(expected_counts, actual_counts) -> ReproductionResult``
    * ``TableMismatch(table_name, expected_count, actual_count)``
    * ``ReproductionResult(matched, mismatches)``

Property 3 (design.md): for any two mappings from table name to row count (one
representing Production_Database, one representing Fly_Database) covering the
same set of table names, ``verify_row_counts`` reports ``matched=True`` with an
empty mismatch list *if and only if* every table's counts are equal; otherwise
it reports ``matched=False`` with a mismatch list containing exactly the tables
whose counts differ, each annotated with its correct expected and actual counts.

The tests are split into:

    * ``test_same_key_set_*`` -- the exact Property 3 statement, over two dicts
      that share the same key set.
    * ``test_differing_key_set_*`` -- the module's documented robustness
      behavior: a table present in only one mapping is a mismatch (verification
      over the union of key sets, using a ``-1`` sentinel for the absent side).
"""
from __future__ import annotations

import pytest
from hypothesis import given, settings, strategies as st

from scripts.verification import (
    ReproductionResult,
    SAMPLE_LIMIT,
    TableMismatch,
    sample_size,
    verify_row_counts,
)


# ---------------------------------------------------------------------------
# Strategy helpers
# ---------------------------------------------------------------------------

# Small alphabet + bounded size keeps table-name sets easy to reason about and
# ensures collisions/overlap between the two mappings happen frequently.
_TABLE_NAMES = st.text(alphabet="abcde", min_size=1, max_size=4)

# Non-negative integer row counts, bounded so equal/unequal draws are common.
_ROW_COUNTS = st.integers(min_value=0, max_value=8)


@st.composite
def same_key_set_mappings(draw):
    """Draw two dicts (expected, actual) over exactly the same key set.

    A set of distinct table names is drawn first; then for each name an
    independent expected and actual count is drawn. Both dicts therefore always
    cover the identical key set, matching Property 3's precondition.
    """
    names = draw(st.sets(_TABLE_NAMES, max_size=6))
    expected: dict[str, int] = {}
    actual: dict[str, int] = {}
    for name in names:
        expected[name] = draw(_ROW_COUNTS)
        actual[name] = draw(_ROW_COUNTS)
    return expected, actual


@st.composite
def arbitrary_mappings(draw):
    """Draw two dicts with independently-chosen (possibly differing) key sets."""
    expected = draw(st.dictionaries(_TABLE_NAMES, _ROW_COUNTS, max_size=6))
    actual = draw(st.dictionaries(_TABLE_NAMES, _ROW_COUNTS, max_size=6))
    return expected, actual


# ---------------------------------------------------------------------------
# Property tests -- same-key-set case (the exact Property 3 statement)
# ---------------------------------------------------------------------------


# Feature: fly-io-migration, Property 3: Row-count verification reports exactly the mismatched tables
@settings(max_examples=20)
@given(mappings=same_key_set_mappings())
def test_same_key_set_reports_exactly_the_mismatched_tables(mappings):
    """For two mappings over the same key set, verify_row_counts reports
    matched=True with no mismatches iff every count is equal, otherwise
    matched=False with exactly the differing tables (correctly annotated)."""
    expected, actual = mappings
    result = verify_row_counts(expected, actual)

    # Independently re-derive the expected mismatch set (does not reuse any of
    # verify_row_counts's internal logic).
    expected_mismatch_names = {
        name for name in expected if expected[name] != actual[name]
    }

    # matched is True IFF there are no differing tables.
    assert result.matched is (len(expected_mismatch_names) == 0)

    reported_names = {m.table_name for m in result.mismatches}

    if result.matched:
        # When matched, the mismatch list is empty.
        assert result.mismatches == []
    else:
        # The reported table names are exactly those whose counts differ.
        assert reported_names == expected_mismatch_names

    # Every reported TableMismatch carries the correct expected/actual counts
    # for that table.
    for mismatch in result.mismatches:
        assert mismatch.expected_count == expected[mismatch.table_name]
        assert mismatch.actual_count == actual[mismatch.table_name]


# ---------------------------------------------------------------------------
# Property test -- differing-key-set robustness (documented union handling)
# ---------------------------------------------------------------------------


# Feature: fly-io-migration, Property 3: Row-count verification reports exactly the mismatched tables
@settings(max_examples=20)
@given(mappings=arbitrary_mappings())
def test_differing_key_set_treats_absent_tables_as_mismatches(mappings):
    """For arbitrary mappings, verification is performed over the union of key
    sets. A table absent from a mapping uses a -1 sentinel and is a mismatch;
    a present-both table mismatches iff its counts differ."""
    expected, actual = mappings
    result = verify_row_counts(expected, actual)

    # Re-derive the expected verdict using the module's documented -1 sentinel
    # for absent tables, over the union of both key sets.
    absent = -1
    all_names = expected.keys() | actual.keys()
    expected_mismatch_names = {
        name
        for name in all_names
        if expected.get(name, absent) != actual.get(name, absent)
    }

    assert result.matched is (len(expected_mismatch_names) == 0)

    reported_names = {m.table_name for m in result.mismatches}
    assert reported_names == expected_mismatch_names

    # Each mismatch carries the documented annotated counts (real value when
    # present, -1 when absent from that mapping).
    for mismatch in result.mismatches:
        assert mismatch.expected_count == expected.get(mismatch.table_name, absent)
        assert mismatch.actual_count == actual.get(mismatch.table_name, absent)

    # A table present in only one mapping must always be reported.
    only_expected = expected.keys() - actual.keys()
    only_actual = actual.keys() - expected.keys()
    assert only_expected <= reported_names
    assert only_actual <= reported_names


# ---------------------------------------------------------------------------
# Example-based tests
# ---------------------------------------------------------------------------


def test_all_equal_is_matched():
    result = verify_row_counts(
        {"customer": 42, "appointment": 130, "alembic_version": 1},
        {"customer": 42, "appointment": 130, "alembic_version": 1},
    )
    assert result == ReproductionResult(matched=True, mismatches=[])


def test_empty_mappings_are_matched():
    result = verify_row_counts({}, {})
    assert result.matched is True
    assert result.mismatches == []


def test_one_differing_table():
    result = verify_row_counts(
        {"customer": 42, "appointment": 130},
        {"customer": 42, "appointment": 129},
    )
    assert result.matched is False
    assert result.mismatches == [
        TableMismatch(table_name="appointment", expected_count=130, actual_count=129)
    ]


def test_multiple_differing_tables_sorted_by_name():
    result = verify_row_counts(
        {"customer": 42, "appointment": 130, "service": 5},
        {"customer": 40, "appointment": 130, "service": 7},
    )
    assert result.matched is False
    # Sorted deterministically by table_name.
    assert result.mismatches == [
        TableMismatch(table_name="customer", expected_count=42, actual_count=40),
        TableMismatch(table_name="service", expected_count=5, actual_count=7),
    ]


def test_table_present_only_in_expected_is_a_mismatch():
    result = verify_row_counts(
        {"customer": 42, "appointment": 130},
        {"customer": 42},
    )
    assert result.matched is False
    assert result.mismatches == [
        TableMismatch(table_name="appointment", expected_count=130, actual_count=-1)
    ]


def test_table_present_only_in_actual_is_a_mismatch():
    result = verify_row_counts(
        {"customer": 42},
        {"customer": 42, "appointment": 130},
    )
    assert result.matched is False
    assert result.mismatches == [
        TableMismatch(table_name="appointment", expected_count=-1, actual_count=130)
    ]


# ---------------------------------------------------------------------------
# Property 4 -- sample size bound
# ---------------------------------------------------------------------------
#
# Feature: fly-io-migration, Property 4: Sample size never exceeds 10 or the
# table's row count
#
# Validates: Requirements 6.4
#
# Property 4 (design.md): for any non-negative table row count, the sampling
# check's computed sample size equals the smaller of 10 and the row count (so a
# 0-row table samples 0 rows, and a table with 9, 10, or 1000 rows samples 9,
# 10, or 10 rows respectively).


# Feature: fly-io-migration, Property 4: Sample size never exceeds 10 or the table's row count
@settings(max_examples=20)
@given(row_count=st.integers(min_value=0, max_value=10_000_000))
def test_sample_size_never_exceeds_ten_or_row_count(row_count):
    """For any non-negative row count, sample_size(n) == min(10, n) and the
    stated invariants hold."""
    result = sample_size(row_count)

    # Core property: exactly the smaller of the limit and the row count.
    assert result == min(SAMPLE_LIMIT, row_count)

    # Invariants stated in the property.
    assert result <= SAMPLE_LIMIT  # never exceeds 10
    assert result <= row_count  # never exceeds the table's row count
    assert result >= 0  # never negative

    # Boundary behavior: saturates at the limit once the table is large enough,
    # otherwise samples every row.
    if row_count >= SAMPLE_LIMIT:
        assert result == SAMPLE_LIMIT
    else:
        assert result == row_count


# ---------------------------------------------------------------------------
# Property 4 -- example-based tests (design's stated examples)
# ---------------------------------------------------------------------------


def test_sample_size_zero_rows():
    assert sample_size(0) == 0


def test_sample_size_nine_rows():
    assert sample_size(9) == 9


def test_sample_size_exactly_ten_rows():
    assert sample_size(10) == 10


def test_sample_size_thousand_rows_caps_at_ten():
    assert sample_size(1000) == 10


def test_sample_size_negative_raises_value_error():
    with pytest.raises(ValueError):
        sample_size(-1)
