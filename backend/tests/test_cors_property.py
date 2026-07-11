"""Tests for CORS allow-list membership decisions (Requirement 3.5).

app._origin_is_allowed(origin, allowed_patterns) is a pure function (no
Flask/request context needed) that decides whether a request's Origin
header should be allowed, given a list of allow-list patterns that are
either exact origins (e.g. "https://example.com") or
`<scheme>://*.<base-domain>`-style wildcard subdomain patterns (e.g.
"https://*.vercel.app"). The wildcard requires at least one subdomain
label: "https://*.vercel.app" matches "https://foo.vercel.app" and
"https://a.b.vercel.app", but NOT the bare "https://vercel.app".

The property test below checks `_origin_is_allowed` against an
independently written reference implementation of the same allow-list
membership specification (exact match, or suffix match against the
wildcard's base domain), using string partition/endswith/split rather
than `_origin_is_allowed`'s regex-based approach, so the two
implementations can't share a bug.

_Requirements: 3.5_
"""
from hypothesis import given, settings, strategies as st

from app import _origin_is_allowed

# --- Independent reference implementation ---------------------------------
#
# Deliberately re-implemented using string partition/endswith/split instead
# of regex, so this doesn't just re-exercise the same matching logic as
# `_wildcard_pattern_to_regex`/`_origin_is_allowed`.

_ALLOWED_LABEL_CHARS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
)


def _is_valid_label(label):
    """A subdomain label is one or more alphanumeric/hyphen characters."""
    return len(label) > 0 and all(c in _ALLOWED_LABEL_CHARS for c in label)


def reference_is_allowed(origin, allowed_patterns):
    """Independent reference implementation of allow-list membership.

    For each pattern: exact string match for non-wildcard patterns, or
    (same scheme) + (host is a strict subdomain of the wildcard's base
    domain, i.e. host ends with ".<base-domain>" with a non-empty,
    dot-label-valid prefix) for wildcard patterns.
    """
    for pattern in allowed_patterns:
        if "*" not in pattern:
            if origin == pattern:
                return True
            continue

        scheme, sep, rest = pattern.partition("://")
        if not sep or not rest.startswith("*."):
            # Not a well-formed "<scheme>://*.<base-domain>" pattern.
            continue
        base_domain = rest[2:]

        origin_scheme, osep, host = origin.partition("://")
        if not osep or origin_scheme != scheme:
            continue

        suffix = "." + base_domain
        if not host.endswith(suffix):
            continue

        prefix = host[: len(host) - len(suffix)]
        if not prefix:
            # Bare base domain does not satisfy the wildcard.
            continue

        labels = prefix.split(".")
        if all(_is_valid_label(label) for label in labels):
            return True

    return False


# --- Hypothesis strategies --------------------------------------------------
#
# Constrained to well-formed inputs matching the documented CORS_ALLOWED_ORIGINS
# format (exact "<scheme>://<host>" origins, or "<scheme>://*.<base-domain>"
# wildcard patterns). Malformed patterns (no "://", a bare "*", multiple "*"s,
# ports, paths, or non-domain characters) are outside the documented spec for
# CORS_ALLOWED_ORIGINS entries, so the strategy avoids generating them rather
# than encoding a potentially-incorrect guess about their semantics.

_SCHEMES = ["http", "https"]
_BASE_DOMAINS = ["vercel.app", "example.com", "test.io"]

_label_strategy = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-",
    min_size=1,
    max_size=8,
)


@st.composite
def _subdomain_prefix(draw, min_labels=1, max_labels=3):
    n = draw(st.integers(min_value=min_labels, max_value=max_labels))
    labels = draw(st.lists(_label_strategy, min_size=n, max_size=n))
    return ".".join(labels)


@st.composite
def _host_strategy(draw):
    base = draw(st.sampled_from(_BASE_DOMAINS))
    if draw(st.booleans()):
        prefix = draw(_subdomain_prefix())
        return f"{prefix}.{base}"
    return base


@st.composite
def origin_strategy(draw):
    scheme = draw(st.sampled_from(_SCHEMES))
    host = draw(_host_strategy())
    return f"{scheme}://{host}"


@st.composite
def exact_pattern_strategy(draw):
    return draw(origin_strategy())


@st.composite
def wildcard_pattern_strategy(draw):
    scheme = draw(st.sampled_from(_SCHEMES))
    base = draw(st.sampled_from(_BASE_DOMAINS))
    return f"{scheme}://*.{base}"


allowed_pattern_strategy = st.one_of(
    exact_pattern_strategy(), wildcard_pattern_strategy()
)


# --- Property test -----------------------------------------------------------


# Feature: fly-io-migration, Property 6: The CORS allow-list decision matches independent allow-list membership
@settings(max_examples=20)
@given(
    patterns=st.lists(allowed_pattern_strategy, max_size=5),
    origin=origin_strategy(),
)
def test_origin_is_allowed_matches_reference_implementation(patterns, origin):
    assert _origin_is_allowed(origin, patterns) == reference_is_allowed(
        origin, patterns
    )


# --- Example-based tests -----------------------------------------------------


def test_exact_match_is_allowed():
    assert _origin_is_allowed(
        "https://example.com", ["https://example.com"]
    )


def test_exact_match_different_origin_is_rejected():
    assert not _origin_is_allowed(
        "https://other.com", ["https://example.com"]
    )


def test_wildcard_matches_single_subdomain():
    assert _origin_is_allowed(
        "https://foo.vercel.app", ["https://*.vercel.app"]
    )


def test_wildcard_matches_multi_level_subdomain():
    assert _origin_is_allowed(
        "https://a.b.vercel.app", ["https://*.vercel.app"]
    )


def test_wildcard_does_not_match_bare_base_domain():
    assert not _origin_is_allowed(
        "https://vercel.app", ["https://*.vercel.app"]
    )


def test_wildcard_rejects_scheme_mismatch():
    assert not _origin_is_allowed(
        "http://foo.vercel.app", ["https://*.vercel.app"]
    )


def test_exact_pattern_rejects_scheme_mismatch():
    assert not _origin_is_allowed(
        "http://example.com", ["https://example.com"]
    )


def test_no_patterns_rejects_any_origin():
    assert not _origin_is_allowed("https://example.com", [])


def test_multiple_patterns_matches_any():
    patterns = ["https://example.com", "https://*.vercel.app"]
    assert _origin_is_allowed("https://foo.vercel.app", patterns)
    assert _origin_is_allowed("https://example.com", patterns)
    assert not _origin_is_allowed("https://other.com", patterns)
