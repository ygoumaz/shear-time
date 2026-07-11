"""Property-based and example tests for the read-only write-guard classifier.

# Feature: fly-io-migration, Property 5: The read-only write-guard rejects all
# write statements and allows all read statements

Validates: Requirements 6.7

These tests exercise ``scripts/write_guard.py``'s public API:

    * ``is_read_only(sql) -> bool``
    * ``enforce_read_only(sql) -> None`` (raises ``WriteAttemptError``)
    * ``WriteAttemptError`` (a subclass of ``PermissionError``)

Property 5 (design.md): for any SQL statement string classified as a data- or
schema-modifying statement (INSERT, UPDATE, DELETE, DROP, ALTER, TRUNCATE,
CREATE, COPY ... FROM, and case/whitespace variations thereof), the write-guard
rejects it before execution; for any read-only statement (SELECT, SHOW,
COPY ... TO, and case/whitespace variations thereof), the write-guard allows
it to proceed.

The Hypothesis strategies below are aligned precisely with write_guard.py's
documented classification logic:

    * SELECT / SHOW  -> classified purely on the leading keyword, so the
      trailing body is arbitrary (it can even contain the word INSERT and the
      statement is still read-only).
    * COPY           -> classified by the FIRST of TO / FROM encountered while
      scanning tokens left-to-right. Read COPY statements are therefore built
      as ``COPY <table> TO <target>`` with no FROM token before the TO, and
      write COPY statements as ``COPY <table> FROM <source>`` with no TO token
      before the FROM.
    * INSERT/UPDATE/DELETE/DROP/ALTER/TRUNCATE/CREATE -> classified on the
      leading keyword, body arbitrary.
    * WITH           -> read-only only if the whole statement contains a
      SELECT whole-word and no INSERT/UPDATE/DELETE whole-word.
"""
from __future__ import annotations

import pytest
from hypothesis import given, settings, strategies as st

from scripts.write_guard import WriteAttemptError, enforce_read_only, is_read_only


# ---------------------------------------------------------------------------
# Shared strategy helpers
# ---------------------------------------------------------------------------

# Whitespace runs used between/around tokens: spaces, tabs, newlines. write_guard
# collapses any run of internal whitespace to a single separator via str.split().
_WS = st.text(alphabet=" \t\n", min_size=1, max_size=3)
_OPTIONAL_WS = st.text(alphabet=" \t\n", min_size=0, max_size=3)


def mixed_case(word: str) -> st.SearchStrategy[str]:
    """Return a strategy producing random upper/lower case variants of ``word``.

    Every character is independently upper- or lower-cased, covering the
    upper/lower/mixed case variations Property 5 requires.
    """
    if not word:
        return st.just("")
    return st.tuples(
        *[st.sampled_from([c.lower(), c.upper()]) for c in word]
    ).map("".join)


# Safe identifiers/targets that never tokenize to a bare "TO" or "FROM", so they
# cannot flip the left-to-right COPY direction scan.
_TABLES = ["customers", "appointment", "my_table", "public.data", "orders"]
_COPY_TO_TARGETS = ["STDOUT", "'/tmp/out.csv'", "'/data/export.dat'"]
_COPY_FROM_SOURCES = ["STDIN", "'/tmp/in.csv'", "'/data/import.dat'"]

# Arbitrary trailing body. For SELECT/SHOW and the simple write keywords this
# body has no effect on classification (only the leading keyword matters), so it
# is deliberately unconstrained -- including bodies that mention other keywords.
_ARBITRARY_BODY = st.text(max_size=25)


# ---------------------------------------------------------------------------
# Write-statement strategies (should be rejected)
# ---------------------------------------------------------------------------

_SIMPLE_WRITE_KEYWORDS = [
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "TRUNCATE",
    "CREATE",
]


@st.composite
def simple_write_statement(draw) -> str:
    """A statement whose leading keyword denotes a write/schema change."""
    keyword = draw(st.sampled_from(_SIMPLE_WRITE_KEYWORDS))
    keyword_variant = draw(mixed_case(keyword))
    lead = draw(_OPTIONAL_WS)
    sep = draw(_WS)
    body = draw(_ARBITRARY_BODY)
    trail = draw(_OPTIONAL_WS)
    return f"{lead}{keyword_variant}{sep}{body}{trail}"


@st.composite
def copy_from_statement(draw) -> str:
    """``COPY <table> FROM <source>`` -- imports data, a write."""
    copy_variant = draw(mixed_case("COPY"))
    from_variant = draw(mixed_case("FROM"))
    table = draw(st.sampled_from(_TABLES))
    source = draw(st.sampled_from(_COPY_FROM_SOURCES))
    lead = draw(_OPTIONAL_WS)
    trail = draw(_OPTIONAL_WS)
    ws1 = draw(_WS)
    ws2 = draw(_WS)
    ws3 = draw(_WS)
    return f"{lead}{copy_variant}{ws1}{table}{ws2}{from_variant}{ws3}{source}{trail}"


@st.composite
def with_write_statement(draw) -> str:
    """A ``WITH`` CTE whose top-level statement is data-modifying (a write).

    Contains a DELETE/UPDATE/INSERT whole-word, so write_guard's WITH handling
    classifies it as not read-only.
    """
    modifier = draw(st.sampled_from(["DELETE FROM", "UPDATE", "INSERT INTO"]))
    template = (
        f"WITH recent AS (SELECT id FROM customers) "
        f"{modifier} customers WHERE id IN (SELECT id FROM recent)"
    )
    lead = draw(_OPTIONAL_WS)
    trail = draw(_OPTIONAL_WS)
    return lead + draw(mixed_case(template)) + trail


write_statement = st.one_of(
    simple_write_statement(),
    copy_from_statement(),
    with_write_statement(),
)


# ---------------------------------------------------------------------------
# Read-statement strategies (should be allowed)
# ---------------------------------------------------------------------------

_SIMPLE_READ_KEYWORDS = ["SELECT", "SHOW"]


@st.composite
def simple_read_statement(draw) -> str:
    """A statement whose leading keyword is SELECT or SHOW.

    write_guard classifies SELECT/SHOW purely on the leading keyword, so the
    trailing body is arbitrary and cannot flip the classification.
    """
    keyword = draw(st.sampled_from(_SIMPLE_READ_KEYWORDS))
    keyword_variant = draw(mixed_case(keyword))
    lead = draw(_OPTIONAL_WS)
    sep = draw(_WS)
    body = draw(_ARBITRARY_BODY)
    trail = draw(_OPTIONAL_WS)
    return f"{lead}{keyword_variant}{sep}{body}{trail}"


@st.composite
def copy_to_statement(draw) -> str:
    """``COPY <table> TO <target>`` -- exports data, read-only.

    No FROM token appears before the TO, so the left-to-right direction scan
    returns read-only.
    """
    copy_variant = draw(mixed_case("COPY"))
    to_variant = draw(mixed_case("TO"))
    table = draw(st.sampled_from(_TABLES))
    target = draw(st.sampled_from(_COPY_TO_TARGETS))
    lead = draw(_OPTIONAL_WS)
    trail = draw(_OPTIONAL_WS)
    ws1 = draw(_WS)
    ws2 = draw(_WS)
    ws3 = draw(_WS)
    return f"{lead}{copy_variant}{ws1}{table}{ws2}{to_variant}{ws3}{target}{trail}"


@st.composite
def with_read_statement(draw) -> str:
    """A ``WITH`` CTE whose top-level statement is a SELECT (read-only).

    Contains a SELECT whole-word and no INSERT/UPDATE/DELETE whole-word.
    """
    template = (
        "WITH recent AS (SELECT id FROM customers) "
        "SELECT id FROM recent ORDER BY id"
    )
    lead = draw(_OPTIONAL_WS)
    trail = draw(_OPTIONAL_WS)
    return lead + draw(mixed_case(template)) + trail


read_statement = st.one_of(
    simple_read_statement(),
    copy_to_statement(),
    with_read_statement(),
)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


# Feature: fly-io-migration, Property 5: The read-only write-guard rejects all write statements and allows all read statements
@settings(max_examples=20)
@given(sql=write_statement)
def test_write_statements_are_rejected(sql):
    """Every write/schema-modifying statement is classified not-read-only and
    is rejected by enforce_read_only before execution."""
    assert is_read_only(sql) is False
    with pytest.raises(WriteAttemptError):
        enforce_read_only(sql)


# Feature: fly-io-migration, Property 5: The read-only write-guard rejects all write statements and allows all read statements
@settings(max_examples=20)
@given(sql=read_statement)
def test_read_statements_are_allowed(sql):
    """Every read-only statement is classified read-only and enforce_read_only
    allows it to proceed (does not raise)."""
    assert is_read_only(sql) is True
    enforce_read_only(sql)  # must not raise


# ---------------------------------------------------------------------------
# Example-based tests
# ---------------------------------------------------------------------------


def test_plain_select_is_read_only():
    assert is_read_only("SELECT * FROM customers") is True
    enforce_read_only("SELECT * FROM customers")


def test_lowercase_insert_is_rejected():
    assert is_read_only("insert into customers (name) values ('x')") is False
    with pytest.raises(WriteAttemptError):
        enforce_read_only("insert into customers (name) values ('x')")


def test_copy_to_is_read_only():
    assert is_read_only("COPY customers TO STDOUT") is True
    enforce_read_only("COPY customers TO STDOUT")


def test_copy_from_is_rejected():
    assert is_read_only("COPY customers FROM STDIN") is False
    with pytest.raises(WriteAttemptError):
        enforce_read_only("COPY customers FROM STDIN")


def test_drop_is_rejected():
    assert is_read_only("DROP TABLE customers") is False
    with pytest.raises(WriteAttemptError):
        enforce_read_only("DROP TABLE customers")


def test_truncate_is_rejected():
    assert is_read_only("TRUNCATE customers") is False
    with pytest.raises(WriteAttemptError):
        enforce_read_only("TRUNCATE customers")


def test_unknown_keyword_is_rejected_fail_safe():
    # VACUUM is neither a recognized read-only nor write keyword; the fail-safe
    # default rejects it.
    assert is_read_only("VACUUM ANALYZE") is False
    with pytest.raises(WriteAttemptError):
        enforce_read_only("VACUUM ANALYZE")


def test_empty_string_is_rejected():
    assert is_read_only("") is False
    with pytest.raises(WriteAttemptError):
        enforce_read_only("")


def test_whitespace_only_is_rejected():
    assert is_read_only("   \t\n  ") is False
    with pytest.raises(WriteAttemptError):
        enforce_read_only("   \t\n  ")


def test_write_attempt_error_is_permission_error():
    assert issubclass(WriteAttemptError, PermissionError)
