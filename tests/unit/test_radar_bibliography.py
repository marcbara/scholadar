from datetime import date

from research_intel.models.paper import Paper
from research_intel.radar.bibliography import versioned_duplicate_paper_ids


def _paper(paper_id: int, title: str, doi: str | None) -> Paper:
    return Paper(
        id=paper_id,
        title=title,
        doi=doi,
        publication_date=date(2026, 7, 31),
        ingestion_status="normalized",
    )


def test_concept_doi_is_preferred_over_same_titled_version() -> None:
    concept = _paper(1, "Learning-Augmented Optimization Systems", "10.25394/pgs.33101948")
    version = _paper(2, " Learning-Augmented   Optimization Systems ", "10.25394/pgs.33101948.v1")

    assert versioned_duplicate_paper_ids([version, concept]) == {2}


def test_version_suffix_does_not_collapse_a_different_title() -> None:
    concept = _paper(1, "Dataset record", "10.1000/item")
    version = _paper(2, "Revised analysis", "10.1000/item.v1")

    assert versioned_duplicate_paper_ids([concept, version]) == set()


def test_ordinary_distinct_dois_are_never_collapsed() -> None:
    first = _paper(1, "Same title", "10.1000/first")
    second = _paper(2, "Same title", "10.1000/second")

    assert versioned_duplicate_paper_ids([first, second]) == set()
