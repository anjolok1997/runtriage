"""A stand-in for a third-party reviews API, so the demo runs offline.

The SCENARIO environment variable makes it misbehave in ways real APIs do.
This simulates ingestion; it is not a real Airbyte or vendor connector.
"""
import os


class RateLimitError(Exception):
    pass


class AuthError(Exception):
    pass


REVIEWS = [
    {"id": 1, "review_text": "Delivery was quick, great service", "rating": 5},
    {"id": 2, "review_text": "App keeps crashing at checkout", "rating": 1},
    {"id": 3, "review_text": "Good value but slow support", "rating": 3},
    {"id": 4, "review_text": "Refund took three weeks", "rating": 2},
]


def fetch_reviews() -> list[dict]:
    scenario = os.environ.get("SCENARIO", "ok")
    if scenario == "rate_limit":
        raise RateLimitError("HTTP 429 Too Many Requests: retry after 60 seconds")
    if scenario == "expired_token":
        raise AuthError("HTTP 401 Unauthorized: access token expired")
    if scenario == "renamed_field":  # the vendor renames a field without notice
        return [{"id": r["id"], "body": r["review_text"], "rating": r["rating"]} for r in REVIEWS]
    if scenario == "empty_response":  # the API answers 200 with no data
        return []
    return REVIEWS
