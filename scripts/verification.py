"""Row-count verification for the data reproduction procedure.

# Feature: fly-io-migration, Property 3: Row-count verification reports
# exactly the mismatched tables

This module provides the pure verification step of the Production_Database ->
Fly_Database reproduction procedure (see ``scripts/reproduce_prod_data.py``).
After the data has been copied, the orchestration script counts the rows of
every table in both databases and calls :func:`verify_row_counts` to decide
whether the copy is faithful. When any table's counts differ the procedure
must report each mismatched table with its expected (Production_Database) and
actual (Fly_Database) counts and leave the live file untouched (Requirement 6
Acceptance Criteria 2 and 3).

Data model
----------
``TableRowCounts`` is a plain mapping from table name to row count, e.g.
``{"customer": 42, "appointment": 130, "alembic_version": 1}``.

:class:`TableMismatch` records a single differing table: its ``table_name``,
the ``expected_count`` (from Production_Database) and the ``actual_count``
(from Fly_Database).

:class:`ReproductionResult` reports the overall verdict: ``matched`` is
``True`` only when every table's counts are equal, and ``mismatches`` lists
one :class:`TableMismatch` per differing table (empty when ``matched`` is
``True``).

Same-key-set guarantee (Property 3)
------------------------------------
When ``expected_counts`` and ``actual_counts`` cover the same set of table
names, :func:`verify_row_counts` reports ``matched=True`` with an empty
mismatch list *if and only if* every table's counts are equal; otherwise it
reports ``matched=False`` with a mismatch list containing exactly the tables
whose counts differ, each annotated with its correct expected and actual
counts. Two empty mappings are considered matched (vacuously true).

Differing-key-set handling
--------------------------
Property 3 assumes both mappings cover the same tables. For robustness, a
table present in only one mapping is treated as a mismatch: the reproduction
must produce the *same* set of tables with the *same* counts, so a table that
is missing on one side cannot be considered a faithful copy. Verification is
therefore performed over the union of both key sets, and a table absent from a
mapping is treated as having a count of ``0`` for the comparison while its
mismatch is annotated with the actual present/absent values. This keeps the
core same-key-set behavior exact while giving a deterministic, sensible result
for asymmetric inputs.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "TableMismatch",
    "ReproductionResult",
    "verify_row_counts",
    "SAMPLE_LIMIT",
    "sample_size",
]

# Feature: fly-io-migration, Property 4: Sample size never exceeds 10 or the
# table's row count
#
# The content-level sampling check (Requirement 6 Acceptance Criterion 4)
# compares "at least 10 rows per table, or all rows for tables with fewer than
# 10 rows (including zero rows for empty tables)". SAMPLE_LIMIT is that upper
# bound of 10.
SAMPLE_LIMIT: int = 10

# A sentinel count used when a table is absent from one of the mappings. It is
# chosen so that an absent table always compares unequal to any real
# (non-negative) row count, forcing it to be reported as a mismatch.
_ABSENT: int = -1


@dataclass(frozen=True)
class TableMismatch:
    """A single table whose Fly_Database count differs from Production_Database.

    ``expected_count`` is the row count from Production_Database and
    ``actual_count`` is the row count from Fly_Database. A count of ``-1``
    indicates the table was absent from the corresponding mapping.
    """

    table_name: str
    expected_count: int
    actual_count: int


@dataclass
class ReproductionResult:
    """The verdict of a row-count verification.

    ``matched`` is ``True`` only when every table's counts are equal, in which
    case ``mismatches`` is empty. Otherwise ``matched`` is ``False`` and
    ``mismatches`` contains one :class:`TableMismatch` per differing table,
    sorted by ``table_name``.
    """

    matched: bool
    mismatches: list[TableMismatch] = field(default_factory=list)


def verify_row_counts(
    expected_counts: dict[str, int],
    actual_counts: dict[str, int],
) -> ReproductionResult:
    """Compare per-table row counts and report any mismatches.

    :param expected_counts: table name -> row count from Production_Database.
    :param actual_counts: table name -> row count from Fly_Database.
    :returns: a :class:`ReproductionResult`. ``matched`` is ``True`` with an
        empty ``mismatches`` list when every table's counts are equal;
        otherwise ``matched`` is ``False`` with one :class:`TableMismatch` per
        differing table, sorted deterministically by ``table_name``.

    A table present in only one mapping is treated as a mismatch (see the
    module docstring for the rationale). Two empty mappings are matched.
    """
    mismatches: list[TableMismatch] = []

    # Compare over the union of both key sets so a table missing from either
    # side is detected. Sorting yields deterministic, stable output.
    for table_name in sorted(expected_counts.keys() | actual_counts.keys()):
        expected_count = expected_counts.get(table_name, _ABSENT)
        actual_count = actual_counts.get(table_name, _ABSENT)
        if expected_count != actual_count:
            mismatches.append(
                TableMismatch(
                    table_name=table_name,
                    expected_count=expected_count,
                    actual_count=actual_count,
                )
            )

    return ReproductionResult(matched=not mismatches, mismatches=mismatches)


def sample_size(row_count: int) -> int:
    """Return the number of rows to sample for the content-level check.

    The sample size is ``min(10, row_count)`` per Requirement 6 Acceptance
    Criterion 4: sample at least 10 rows per table, or all rows for tables with
    fewer than 10 rows (a 0-row table samples 0 rows). For example,
    ``sample_size(0) == 0``, ``sample_size(9) == 9``, ``sample_size(10) == 10``
    and ``sample_size(1000) == 10``.

    :param row_count: the table's row count. Must be non-negative.
    :returns: ``min(SAMPLE_LIMIT, row_count)``.
    :raises ValueError: if ``row_count`` is negative. Row counts are
        non-negative by definition, so a negative value indicates a caller
        error rather than a valid input. Property 4 only quantifies over
        non-negative counts; this guard makes the function robust against
        misuse. This is a pure function with no I/O.
    """
    if row_count < 0:
        raise ValueError(f"row_count must be non-negative, got {row_count}")
    return min(SAMPLE_LIMIT, row_count)
