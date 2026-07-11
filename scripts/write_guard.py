"""Read-only write-guard SQL classifier.

# Feature: fly-io-migration, Property 5: The read-only write-guard rejects all
# write statements and allows all read statements

This module protects the Production_Database from any accidental write during
the data reproduction procedure (see ``scripts/reproduce_prod_data.py``). It
classifies a SQL statement string as *read-only* or *write/schema-modifying*
based on its leading significant keyword, and provides an enforcement wrapper
that rejects (raises on) any non-read-only statement *before* it is sent to
the database. This structurally satisfies Requirement 6 Acceptance Criteria 6
and 7 rather than relying on runtime detection of write attempts.

Classification rules
---------------------
Read-only (``is_read_only`` returns ``True``):
    * ``SELECT``  - queries data.
    * ``SHOW``    - reports server/session settings.
    * ``COPY ... TO``   - exports data *out* of the database (read-only).
    * ``WITH ... SELECT`` - a common-table-expression whose top-level
      statement is a ``SELECT`` (read-only). A ``WITH`` whose top-level
      statement is data-modifying (``INSERT``/``UPDATE``/``DELETE``) is a
      write and is rejected.

Write / schema-modifying (``is_read_only`` returns ``False``):
    * ``INSERT``, ``UPDATE``, ``DELETE`` - data modification.
    * ``DROP``, ``ALTER``, ``TRUNCATE``, ``CREATE`` - schema modification.
    * ``COPY ... FROM`` - imports data *into* a table (a write).

Normalization
-------------
Classification is case-insensitive and whitespace-insensitive: the statement
is stripped of leading/trailing whitespace, comparisons are done in upper
case, and any run of internal whitespace (spaces, tabs, newlines) is treated
as a single separator when locating the leading keyword and inspecting the
``COPY`` direction / ``WITH`` body.

Fail-safe default
-----------------
Any statement whose leading keyword is empty, unrecognized, or otherwise not
explicitly classified as read-only is treated as **NOT read-only** (rejected).
Because the sole purpose of this guard is to protect Production_Database from
accidental writes, the safe default when in doubt is to reject.
"""

from __future__ import annotations

import re

__all__ = ["WriteAttemptError", "is_read_only", "enforce_read_only"]


class WriteAttemptError(PermissionError):
    """Raised when a non-read-only statement is guarded against execution.

    Subclasses :class:`PermissionError` so callers may catch either type.
    """


# Leading keywords that begin a read-only statement (subject to the extra
# COPY/WITH checks below).
_READ_ONLY_KEYWORDS = frozenset({"SELECT", "SHOW"})

# Leading keywords that unconditionally denote a write/schema-modifying
# statement. Kept for documentation/clarity; the classifier fails safe on
# anything not proven read-only, so this set is not strictly required for
# correctness.
_WRITE_KEYWORDS = frozenset(
    {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE"}
)


def _tokens(sql: str) -> list[str]:
    """Return the upper-cased, whitespace-split tokens of ``sql``.

    Leading/trailing whitespace is removed and any internal run of whitespace
    collapses to a single separator, so token detection is insensitive to the
    exact spacing used between keywords.
    """
    return sql.upper().split()


def _copy_is_read_only(tokens: list[str]) -> bool:
    """Classify a ``COPY`` statement.

    ``COPY ... TO`` exports data out of the database and is read-only.
    ``COPY ... FROM`` imports data into a table and is a write. If neither
    direction keyword is present, fail safe and treat it as a write.
    """
    # Look at direction keywords appearing after the leading COPY token.
    for token in tokens[1:]:
        if token == "TO":
            return True
        if token == "FROM":
            return False
    # Ambiguous COPY with no direction: fail safe.
    return False


def _with_is_read_only(sql_upper: str) -> bool:
    """Classify a ``WITH`` (CTE) statement.

    A CTE is read-only only when its top-level statement is a ``SELECT``. If
    the top-level statement is data-modifying (``INSERT``/``UPDATE``/
    ``DELETE``) it is a write. Because parsing arbitrary nested CTEs precisely
    is out of scope for this guard, we fail safe: a ``WITH`` statement is
    considered read-only only if it contains no data-modifying keyword as a
    whole word and does contain a ``SELECT`` as a whole word.
    """
    has_modifying = re.search(r"\b(INSERT|UPDATE|DELETE)\b", sql_upper) is not None
    if has_modifying:
        return False
    return re.search(r"\bSELECT\b", sql_upper) is not None


def is_read_only(sql: str) -> bool:
    """Return ``True`` if ``sql`` is a read-only statement, else ``False``.

    The classification is case- and whitespace-insensitive and fails safe:
    any statement not positively identified as read-only returns ``False``.

    See the module docstring for the full classification rules.
    """
    if not isinstance(sql, str):
        # Fail safe on non-string input.
        return False

    tokens = _tokens(sql)
    if not tokens:
        # Empty / whitespace-only statement: nothing to run, fail safe.
        return False

    leading = tokens[0]

    if leading in _READ_ONLY_KEYWORDS:
        return True

    if leading == "COPY":
        return _copy_is_read_only(tokens)

    if leading == "WITH":
        return _with_is_read_only(sql.upper())

    # Explicit write keywords and every unrecognized leading keyword fail safe.
    return False


def enforce_read_only(sql: str) -> None:
    """Raise :class:`WriteAttemptError` if ``sql`` is not read-only.

    Used to guard the Production_Database connection: the statement is checked
    *before* it is sent to the database, so a rejected statement aborts the
    procedure immediately without touching the live data (Requirement 6
    Acceptance Criteria 6 and 7).
    """
    if not is_read_only(sql):
        raise WriteAttemptError(
            "Refusing to send non-read-only statement to Production_Database: "
            f"{sql!r}"
        )
