"""Pure-function tests for dedup title matching (no DB — see
tests/integration for the full auto-merge-vs-candidate behavior against a
real Postgres instance)."""

from __future__ import annotations

from difflib import SequenceMatcher

from research_intel.ingest.deduplicate import FUZZY_TITLE_THRESHOLD, _normalize_title


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, _normalize_title(a), _normalize_title(b)).ratio()


def test_normalize_title_collapses_whitespace_and_case() -> None:
    assert _normalize_title("  Adaptive   LARGE Neighborhood\tSearch ") == "adaptive large neighborhood search"


def test_near_identical_titles_exceed_threshold() -> None:
    a = "Adaptive Large Neighborhood Search for the Capacitated Vehicle Routing Problem"
    b = "Adaptive Large Neighborhood Search for the  Capacitated Vehicle  Routing Problem"  # extra whitespace
    assert _similarity(a, b) >= FUZZY_TITLE_THRESHOLD


def test_distinct_titles_stay_below_threshold() -> None:
    a = "Adaptive Large Neighborhood Search for the Capacitated Vehicle Routing Problem"
    b = "A Survey of Partial Information Decomposition in Neuroscience"
    assert _similarity(a, b) < FUZZY_TITLE_THRESHOLD


def test_journal_extension_of_conference_paper_stays_below_threshold() -> None:
    """A journal extension typically adds substantial new title content — it
    should NOT be treated as the same paper by title similarity alone (review
    correction #3: conservative dedup, false negatives preferred)."""
    conference = "Learned Heuristics for Bin Packing"
    journal_extension = (
        "Learned Heuristics for Bin Packing: An Extended Study with Theoretical Guarantees "
        "and Additional Benchmarks"
    )
    assert _similarity(conference, journal_extension) < FUZZY_TITLE_THRESHOLD
