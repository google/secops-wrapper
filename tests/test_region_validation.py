"""Tests for Chronicle region validation."""

from types import SimpleNamespace

import pytest

from secops.chronicle.client import BaseUrl
from secops.chronicle.data_export import _get_base_url

BAD_REGIONS = [
    "attacker.example.com/?x=",
    "us.evil.com",
    "us/evil",
    "us:443",
    "us\n",
    "US",
    "-us",
    "us-",
    "a" * 64,
    "",
    None,
    123,
]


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


@pytest.mark.parametrize("bad_region", BAD_REGIONS)
def test_base_url_rejects_invalid_region(bad_region):
    with pytest.raises(ValueError, match="Invalid Chronicle region"):
        BaseUrl._get_domain(bad_region)


@pytest.mark.parametrize(
    ("region", "base_url", "expected_url"),
    [
        (
            "us",
            "https://us-chronicle.googleapis.com/v1",
            "https://chronicle.us.rep.googleapis.com/v1alpha",
        ),
        (
            "europe-west2",
            "https://europe-west2-chronicle.googleapis.com/v1",
            "https://chronicle.europe-west2.rep.googleapis.com/v1alpha",
        ),
        (
            "dev",
            "https://autopush-chronicle.sandbox.googleapis.com/v1",
            "https://autopush-chronicle.sandbox.googleapis.com/v1",
        ),
        (
            "staging",
            "https://staging-chronicle.sandbox.googleapis.com/v1",
            "https://staging-chronicle.sandbox.googleapis.com/v1",
        ),
    ],
)
def test_data_export_get_base_url_valid_regions(
    region, base_url, expected_url
):
    client = SimpleNamespace(region=region, base_url=base_url)
    assert _get_base_url(client) == expected_url


@pytest.mark.parametrize("bad_region", BAD_REGIONS)
def test_data_export_get_base_url_rejects_invalid_region(bad_region):
    client = SimpleNamespace(
        region=bad_region,
        base_url="https://us-chronicle.googleapis.com/v1",
    )
    with pytest.raises(ValueError, match="Invalid Chronicle region"):
        _get_base_url(client)
