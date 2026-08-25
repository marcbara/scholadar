from __future__ import annotations

from datetime import date

from research_intel.radar.discovery import (
    FeedbackDiscoverySignals,
    WatchedAuthor,
    plan_discovery_queries,
)


def test_profile_queries_remain_bounded_without_feedback() -> None:
    queries = plan_discovery_queries(
        [f"topic {index}" for index in range(7)],
        FeedbackDiscoverySignals(),
        date(2026, 8, 1),
        max_profile_queries=5,
        max_feedback_queries=2,
        limit_per_source=25,
    )

    assert [query.topics for query in queries] == [[f"topic {index}"] for index in range(5)]
    assert all(query.origin == "profile" for query in queries)
    assert sum(query.limit or 0 for query in queries) == 25


def test_positive_feedback_adds_bounded_author_then_topic_queries() -> None:
    signals = FeedbackDiscoverySignals(
        watched_authors=(WatchedAuthor("Ada Researcher", "A123", 3),),
        topic_scores=(("Adaptive Search", 3), ("Rejected Topic", -3)),
    )
    queries = plan_discovery_queries(
        ["combinatorial optimization"],
        signals,
        date(2026, 8, 1),
        max_profile_queries=5,
        max_feedback_queries=2,
        limit_per_source=25,
    )

    assert len(queries) == 3
    assert queries[1].author_name == "Ada Researcher"
    assert queries[1].author_openalex_id == "A123"
    assert queries[2].topics == ["Adaptive Search"]
    assert [query.origin for query in queries] == ["profile", "feedback", "feedback"]
    assert sum(query.limit or 0 for query in queries) == 25


def test_feedback_expansion_can_be_disabled_and_never_creates_zero_limit_queries() -> None:
    signals = FeedbackDiscoverySignals(
        watched_authors=(WatchedAuthor("Ada Researcher", "A123", 3),),
    )
    disabled = plan_discovery_queries(
        ["optimization"], signals, date(2026, 8, 1), 5, 0, 25
    )
    tiny_budget = plan_discovery_queries(
        ["one", "two", "three"], signals, date(2026, 8, 1), 5, 2, 1
    )

    assert len(disabled) == 1
    assert disabled[0].origin == "profile"
    assert len(tiny_budget) == 1
    assert tiny_budget[0].limit == 1
