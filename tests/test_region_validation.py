"""Tests for Chronicle region validation."""

import pytest

from secops.chronicle.client import BaseUrl


@pytest.mark.parametrize(
    ("region", "expected_domain"),
    [
        ("us", "us-chronicle.googleapis.com"),
        ("eu", "eu-chronicle.googleapis.com"),
        ("europe-west2", "europe-west2-chronicle.googleapis.com"),
        ("asia-southeast1", "asia-southeast1-chronicle.googleapis.com"),
        ("dev", "autopush-chronicle.sandbox.googleapis.com"),
        ("staging", "staging-chronicle.sandbox.googleapis.com"),
    ],
)
def test_base_url_valid_regions(region, expected_domain):
    assert BaseUrl._get_domain(region) == expected_domain


@pytest.mark.parametrize(
    "bad_region",
    [
        "attacker.example.com/?x=",
        "us.evil.com",
        "US",
        "-us",
        "us-",
        "",
        None,
        123,
    ],
)
def test_base_url_rejects_invalid_region(bad_region):
    with pytest.raises(ValueError, match="Invalid Chronicle region"):
        BaseUrl._get_domain(bad_region)
