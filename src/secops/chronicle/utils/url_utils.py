# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Framework-backed URL construction, host pinning, and path safety utilities.

Uses standard Google Cloud and RFC 6570 primitives already in the dependency
tree:
- ``requests.Session.mount()`` for transport-level HTTPS host pinning
- ``google.api_core.path_template`` for Google AIP resource-name validation
- ``uritemplate`` (RFC 6570) for structural path-segment expansion
- ``urllib.parse.urlsplit`` for final outbound URL verification
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlsplit

import requests
import uritemplate
from google.api_core import path_template

# Leading DNS label for "{region}-chronicle.googleapis.com".
# Max 53 chars so "{region}-chronicle" stays within the 63-char RFC 1035 limit.
_REGION_RE = re.compile(r"^[a-z](?:[a-z0-9-]{0,51}[a-z0-9])?$", re.ASCII)
_PROJECT_ID_PART_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$", re.ASCII)
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.ASCII)
_CUSTOMER_ID_RE = re.compile(r"^[A-Za-z0-9-]+$", re.ASCII)

INSTANCE_PATH_TEMPLATE = (
    "projects/{project}/locations/{location}/instances/{instance}"
)

_UNSAFE_SEGMENT_CHARS = frozenset("/\\?#:%;")
_UNSAFE_URL_CHARS = frozenset("\\?#")


def _has_control_chars(value: str) -> bool:
    return any(
        ord(ch) < 0x20
        or 0x7F <= ord(ch) <= 0x9F
        or ch in ("\u2028", "\u2029")
        for ch in value
    )


def validate_region(region: str) -> str:
    """Validate a Chronicle region as a single lowercase RFC 1035 DNS label.

    Args:
        region: Chronicle region identifier (e.g. "us", "europe-west2", "dev").

    Returns:
        The validated region string.

    Raises:
        ValueError: If region is not a valid lowercase region identifier.
    """
    if not isinstance(region, str) or not _REGION_RE.fullmatch(region):
        raise ValueError(
            f"Invalid Chronicle region {region!r}: expected a lowercase "
            "region identifier such as 'us', 'eu', or 'asia-southeast1'."
        )
    return region


def get_domain_for_region(region: str) -> str:
    """Return the validated Chronicle API hostname for a region."""
    validate_region(region)
    if region == "dev":
        return "autopush-chronicle.sandbox.googleapis.com"
    if region == "staging":
        return "staging-chronicle.sandbox.googleapis.com"
    return f"{region}-chronicle.googleapis.com"


def get_rep_domain_for_region(region: str) -> str:
    """Return the validated regional endpoint (REP) hostname for a region."""
    validate_region(region)
    return f"chronicle.{region}.rep.googleapis.com"


def get_allowed_hosts(region: str) -> tuple[str, ...]:
    """Return all trusted HTTPS hostnames for a validated Chronicle region."""
    primary = get_domain_for_region(region)
    if region in ("dev", "staging"):
        return (primary,)
    return (primary, get_rep_domain_for_region(region))


def pin_session_hosts(session: Any, region: str) -> None:
    """Pin a requests.Session to the trusted HTTPS hosts for ``region``.

    Removes the default catch-all ``http://`` and ``https://`` adapters and
    mounts the existing HTTPS adapter only on ``https://<host>/`` prefixes
    for the validated Chronicle region. Any request (or HTTP redirect) to an
    unlisted host, scheme, port, or ``@`` userinfo fails closed with
    ``requests.exceptions.InvalidSchema`` before any socket opens.

    Note: ``google.auth.transport.requests.AuthorizedSession`` performs OAuth
    token refreshes on a separate internal ``_auth_request_session``, so
    pinning the main session does not interfere with token refresh.
    """
    allowed_hosts = get_allowed_hosts(region)
    if not isinstance(session, requests.Session):
        return
    adapters = getattr(session, "adapters", None)
    if not isinstance(adapters, dict):
        return
    adapter = adapters.get("https://")
    if adapter is None:
        adapter = next(iter(adapters.values()), None)
    if adapter is None:
        adapter = requests.adapters.HTTPAdapter()
    adapters.clear()
    for host in allowed_hosts:
        session.mount(f"https://{host}/", adapter)


def validate_project_id(project_id: str) -> str:
    """Validate a GCP project ID, numeric project number, or domain:project."""
    if not isinstance(project_id, str) or not project_id:
        raise ValueError(
            f"Invalid project_id {project_id!r}: expected a GCP project ID, "
            "project number, or domain-scoped project ID."
        )
    if ":" in project_id:
        parts = project_id.split(":")
        if len(parts) != 2:
            raise ValueError(
                f"Invalid project_id {project_id!r}: domain-scoped project IDs "
                "must have a single ':' separator."
            )
        domain, project_part = parts
        labels = domain.split(".")
        if (
            not domain
            or len(domain) > 253
            or len(labels) < 2
            or not all(_DNS_LABEL_RE.fullmatch(label) for label in labels)
            or not _PROJECT_ID_PART_RE.fullmatch(project_part)
        ):
            raise ValueError(
                f"Invalid project_id {project_id!r}: expected a valid "
                "domain-scoped GCP project ID (<domain>:<project-id>)."
            )
        return project_id

    if not _PROJECT_ID_PART_RE.fullmatch(project_id):
        raise ValueError(
            f"Invalid project_id {project_id!r}: expected 2-63 lowercase "
            "alphanumeric or '-' characters."
        )
    return project_id


def validate_customer_id(customer_id: str) -> str:
    """Validate a Chronicle customer/instance identifier."""
    if (
        not isinstance(customer_id, str)
        or customer_id == "-"
        or not _CUSTOMER_ID_RE.fullmatch(customer_id)
    ):
        raise ValueError(
            f"Invalid customer_id {customer_id!r}: expected alphanumeric "
            "characters and hyphens only."
        )
    return customer_id


def build_instance_id(project_id: str, region: str, customer_id: str) -> str:
    """Build and validate a Chronicle instance path via path_template."""
    validate_project_id(project_id)
    validate_region(region)
    validate_customer_id(customer_id)
    location = "us" if region in ("dev", "staging") else region
    return path_template.expand(
        INSTANCE_PATH_TEMPLATE,
        project=project_id,
        location=location,
        instance=customer_id,
    )


def validate_path_segment(
    value: str,
    field_name: str = "resource_id",
    *,
    allow_at: bool = False,
) -> str:
    """Validate a single URL path segment parameter before URI expansion.

    Rejects empty/non-string values, control characters, dot-segments
    (``"."`` / ``".."``), and URL/path delimiters (``/``, ``\\``, ``?``,
    ``#``, ``:``, ``%``, ``;``) so caller input cannot traverse paths,
    redirect to sibling endpoints, or invoke unintended ``:customMethod``
    actions.
    """
    if not isinstance(value, str) or not value or not value.strip():
        raise ValueError(f"Invalid {field_name}: must be a non-empty string.")
    if _has_control_chars(value):
        raise ValueError(
            f"Invalid {field_name}: control characters are not allowed."
        )
    if value in (".", "..") or ".." in value:
        raise ValueError(
            f"Invalid {field_name} {value!r}: path traversal is not allowed."
        )
    if any(ch in _UNSAFE_SEGMENT_CHARS for ch in value):
        raise ValueError(
            f"Invalid {field_name} {value!r}: contains unsafe URL delimiters."
        )
    if not allow_at and "@" in value:
        raise ValueError(
            f"Invalid {field_name} {value!r}: '@' is not allowed for this "
            "identifier."
        )
    return value


def expand_endpoint(
    template: str,
    *,
    allow_at: bool = False,
    **params: str,
) -> str:
    """Expand an RFC 6570 URI template with validated single-segment params.

    Separates static route structure from caller-supplied values using
    ``uritemplate.expand``. When ``allow_at=True`` (for AIP-162 Chronicle rule
    revision IDs such as ``ru_<uuid>@v_<sec>_<nsec>`` or ``ru_<uuid>@-``),
    literal ``@`` characters are preserved as valid RFC 3986 path ``pchar``s.
    """
    expected_vars = set(uritemplate.variables(template))
    provided_vars = set(params)
    if provided_vars != expected_vars:
        raise ValueError(
            f"URI template variable mismatch for {template!r}: "
            f"expected {sorted(expected_vars)}, got {sorted(provided_vars)}."
        )
    validated: dict[str, str] = {}
    for key, val in params.items():
        validated[key] = validate_path_segment(
            val, field_name=key, allow_at=allow_at
        )
    expanded = uritemplate.expand(template, **validated)
    if allow_at:
        # '%' is rejected in validated inputs, so '%40' only comes from '@'.
        expanded = expanded.replace("%40", "@")
    return expanded


def extract_resource_id(
    value: str,
    *,
    collection: str | None = None,
    field_name: str = "resource_id",
    allow_at: bool = False,
) -> str:
    """Extract and validate the terminal resource ID from an AIP name or ID.

    Accepts either a bare single-segment ID or a full Google AIP resource name
    matching ``projects/{p}/locations/{l}/instances/{i}/{collection}/{id}``
    via ``google.api_core.path_template.validate``.
    """
    if not isinstance(value, str) or not value or not value.strip():
        raise ValueError(f"Invalid {field_name}: must be a non-empty string.")
    if value.startswith("projects/"):
        tmpl = (
            f"projects/*/locations/*/instances/*/{collection}/*"
            if collection
            else "projects/*/locations/*/instances/*/*/*"
        )
        if not path_template.validate(tmpl, value):
            raise ValueError(
                f"Invalid {field_name} {value!r}: does not match expected "
                f"resource pattern {tmpl!r}."
            )
        segments = value.split("/")
        # Segment layout: projects/{p}/locations/{l}/instances/{i}/{col}/{id}
        validate_project_id(segments[1])
        validate_region(segments[3])
        validate_customer_id(segments[5])
        validate_path_segment(segments[6], field_name="collection")
        return validate_path_segment(
            segments[7], field_name=field_name, allow_at=allow_at
        )
    return validate_path_segment(
        value, field_name=field_name, allow_at=allow_at
    )


def validate_request_url(
    url: str,
    *,
    allowed_hosts: frozenset[str] | None = None,
) -> str:
    """Verify final assembled HTTPS request URL invariants via ``urlsplit``."""
    if (
        not isinstance(url, str)
        or not url
        or not url.isascii()
        or _has_control_chars(url)
        or any(ch.isspace() for ch in url)
    ):
        raise ValueError(
            "Invalid request URL: empty, non-ASCII, whitespace, or control "
            "chars."
        )
    if "\\" in url:
        raise ValueError(
            f"Invalid request URL {url!r}: backslash not allowed."
        )

    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(
            f"Invalid request URL {url!r}: expected an HTTPS URL with host."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(
            f"Invalid request URL {url!r}: URL userinfo is not allowed."
        )
    if parsed.port is not None or ":" in parsed.netloc:
        raise ValueError(
            f"Invalid request URL {url!r}: explicit port is not allowed."
        )
    if parsed.query or parsed.fragment or "?" in url or "#" in url:
        raise ValueError(
            f"Invalid request URL {url!r}: query or fragment smuggling in "
            "URL path is not allowed."
        )
    if allowed_hosts is not None:
        if parsed.netloc.lower() not in allowed_hosts:
            raise ValueError(
                f"Refusing authenticated request to untrusted host "
                f"{parsed.hostname!r}."
            )

    raw_path = parsed.path
    if (
        not raw_path.startswith("/")
        or "//" in raw_path
        or raw_path.endswith("/")
    ):
        raise ValueError(
            f"Invalid request URL path in {url!r}: empty segment not allowed."
        )
    for segment in raw_path.lstrip("/").split("/"):
        try:
            decoded = unquote(segment, errors="strict")
            decoded_no_literal_colon = unquote(
                segment.replace(":", ""), errors="strict"
            )
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"Invalid UTF-8 percent-encoding in segment {segment!r} "
                f"of {url!r}."
            ) from exc
        if (
            not segment
            or segment in (".", "..")
            or decoded in (".", "..")
            or "/" in decoded
            or "\\" in decoded
            or "?" in decoded
            or "#" in decoded
            or "%" in decoded
            or ";" in segment
            or ";" in decoded
            or ":" in decoded_no_literal_colon
            or ".." in segment
            or ".." in decoded
            or _has_control_chars(decoded)
        ):
            raise ValueError(
                f"Invalid request URL path segment {segment!r} in {url!r}."
            )
    return url


def build_request_url(
    client: Any,
    endpoint_path: str,
    *,
    api_version: Any = None,
) -> str:
    """Build and verify a Chronicle API URL for client and endpoint_path."""
    instance_id = getattr(client, "instance_id", None)
    if not isinstance(instance_id, str) or not instance_id:
        raise ValueError(
            "Invalid instance_id: must be a non-empty string, "
            f"got {type(instance_id).__name__}."
        )
    if (
        _has_control_chars(instance_id)
        or any(ch.isspace() for ch in instance_id)
        or instance_id.startswith("/")
        or instance_id.endswith("/")
        or any(ch in _UNSAFE_URL_CHARS for ch in instance_id)
    ):
        raise ValueError(f"Invalid instance_id {instance_id!r}.")

    if not isinstance(endpoint_path, str) or not endpoint_path:
        raise ValueError("Invalid endpoint_path: must be a non-empty string.")
    if (
        _has_control_chars(endpoint_path)
        or any(ch.isspace() for ch in endpoint_path)
        or endpoint_path.startswith("/")
        or endpoint_path.endswith("/")
        or any(ch in _UNSAFE_URL_CHARS for ch in endpoint_path)
    ):
        raise ValueError(f"Invalid endpoint_path {endpoint_path!r}.")

    if callable(client.base_url):
        base_url = (
            client.base_url(api_version) if api_version else client.base_url()
        )
    else:
        base_url = str(client.base_url)

    base = f"{base_url}/{instance_id}"
    if endpoint_path.startswith(":"):
        url = f"{base}{endpoint_path}"
    else:
        url = f"{base}/{endpoint_path}"

    allowed_hosts = getattr(client, "_allowed_hosts", None)
    if not isinstance(allowed_hosts, frozenset):
        allowed_hosts = None
    return validate_request_url(url, allowed_hosts=allowed_hosts)
