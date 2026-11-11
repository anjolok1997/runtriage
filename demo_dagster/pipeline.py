"""Demo Dagster pipeline: ingest reviews from an API, clean them, load them, summarise them."""
import dagster as dg

from fake_api import fetch_reviews


@dg.asset
def raw_reviews() -> list[dict]:
    """Reviews as returned by the third-party API."""
    return fetch_reviews()


@dg.asset
def clean_reviews(raw_reviews: list[dict]) -> list[dict]:
    """Normalised reviews: trimmed text and an integer rating."""
    return [{"id": r["id"], "text": r["review_text"].strip(), "rating": int(r["rating"])} for r in raw_reviews]


@dg.asset
def reviews_table(clean_reviews: list[dict]) -> int:
    """Loads the cleaned reviews. Refuses to replace the table with nothing."""
    if not clean_reviews:
        raise ValueError("0 rows to load into reviews_table; refusing to overwrite existing data")
    return len(clean_reviews)


@dg.asset
def daily_summary(reviews_table: int) -> dict:
    """Daily counts for the dashboard."""
    return {"reviews_loaded": reviews_table}


ASSETS = [raw_reviews, clean_reviews, reviews_table, daily_summary]
