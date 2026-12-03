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
"""Security unit tests for host-pinned Chronicle transport and URI templates."""

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests
from google.auth.transport.requests import AuthorizedSession

from secops.auth import LogRetry, RetryConfig
from secops.client import SecOpsClient
from secops.chronicle import (
    alert,
    dashboard,
    data_export,
    data_table,
    feeds,
    gemini,
    log_ingest,
    parser,
    rule,
    watchlist,
)
from secops.chronicle.client import BaseUrl, ChronicleClient
from secops.chronicle.models import APIVersion
from secops.chronicle.soar.integration import integrations
from secops.chronicle.utils.format_utils import format_resource_id
from secops.chronicle.utils.request_utils import (
    chronicle_request,
    chronicle_request_bytes,
)
from secops.chronicle.utils.url_utils import (
    expand_endpoint,
    extract_resource_id,
    validate_path_segment,
    validate_request_url,
)
from secops.exceptions import APIError

CUSTOMER_UUID = "a1b2c3d4-e5f6-4321-abcd-ef1234567890"
PROJECT_ID = "secops-project-123"

BAD_REGIONS = [
    "attacker.example#",
    "attacker.example/exfil#",
    "attacker.example.com/?x=",
    "us@attacker.example",
    "us:443",
    "us.evil.com",
    "us/evil",
    "../staging",
    "US",
    "-us",
    "us-",
    "a" * 54,
    "us\r\nHost: evil.example",
    "us\n",
    "us\x00",
    "us\\evil",
    "us%2f..",
    "",
    None,
    123,
]


@pytest.fixture(name="chronicle_client")
def _chronicle_client() -> ChronicleClient:
    """Create a real ChronicleClient with a mocked session."""
    with patch("secops.auth.SecOpsAuth") as mock_auth:
        mock_session = Mock()
        mock_session.headers = {}
        mock_resp = Mock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "application/json"}
        mock_resp.text = "{}"
        mock_resp.json.return_value = {}
        mock_resp.content = b"PK\x03\x04"
        mock_session.request.return_value = mock_resp
        mock_auth.return_value.session = mock_session
        return ChronicleClient(
            customer_id=CUSTOMER_UUID,
            project_id=PROJECT_ID,
            region="us",
        )


class TestSessionHostPinning:
    """Verify AuthorizedSession removes catch-all adapters and pins hosts."""

    def test_authorized_session_mounts_only_region_hosts(self) -> None:
        with patch(
            "secops.auth.SecOpsAuth._get_credentials",
            return_value=Mock(),
        ):
            client = ChronicleClient(
                customer_id=CUSTOMER_UUID,
                project_id=PROJECT_ID,
                region="us",
            )

        assert set(client.session.adapters.keys()) == {
            "https://us-chronicle.googleapis.com/",
            "https://chronicle.us.rep.googleapis.com/",
        }
        # OAuth token-refresh session remains independent and intact.
        assert "https://" in client.session._auth_request_session.adapters

    def test_sandbox_session_mounts_only_sandbox_host(self) -> None:
        with patch(
            "secops.auth.SecOpsAuth._get_credentials",
            return_value=Mock(),
        ):
            client = ChronicleClient(
                customer_id=CUSTOMER_UUID,
                project_id=PROJECT_ID,
                region="staging",
            )
        assert list(client.session.adapters.keys()) == [
            "https://staging-chronicle.sandbox.googleapis.com/",
        ]

    def test_multi_region_secops_client_keeps_independent_pinned_sessions(
        self,
    ) -> None:
        with patch(
            "secops.auth.SecOpsAuth._get_credentials",
            return_value=Mock(),
        ):
            sdk = SecOpsClient()
            us_client = sdk.chronicle(
                customer_id=CUSTOMER_UUID, project_id=PROJECT_ID, region="us"
            )
            eu_client = sdk.chronicle(
                customer_id=CUSTOMER_UUID, project_id=PROJECT_ID, region="eu"
            )
            # Accessing sdk.auth.session must not re-mount catch-all adapters
            # onto either regional ChronicleClient session.
            _ = sdk.auth.session

        assert us_client.session is not eu_client.session
        assert us_client.session.get_adapter(
            "https://us-chronicle.googleapis.com/v1alpha/rules"
        )
        assert eu_client.session.get_adapter(
            "https://eu-chronicle.googleapis.com/v1alpha/rules"
        )
        with pytest.raises(requests.exceptions.InvalidSchema):
            us_client.session.get_adapter(
                "https://eu-chronicle.googleapis.com/v1alpha/rules"
            )
        with pytest.raises(requests.exceptions.InvalidSchema):
            eu_client.session.get_adapter(
                "https://us-chronicle.googleapis.com/v1alpha/rules"
            )

    def test_caller_supplied_session_is_not_mutated(self) -> None:
        custom_session = AuthorizedSession(Mock())
        client = ChronicleClient(
            customer_id=CUSTOMER_UUID,
            project_id=PROJECT_ID,
            region="us",
            session=custom_session,
        )
        # Caller's session keeps its default adapters for other APIs.
        assert "https://" in custom_session.adapters
        # SDK request boundary still enforces allowed hosts.
        client.base_url = "https://attacker.example/v1alpha"
        with pytest.raises(ValueError, match="untrusted host"):
            chronicle_request(client, method="GET", endpoint_path="rules")

    @pytest.mark.parametrize(
        "untrusted_url",
        [
            "https://attacker.example#-chronicle.googleapis.com/v1alpha/rules",
            "https://us-chronicle.googleapis.com.evil.com/v1alpha/rules",
            "https://us-chronicle.googleapis.com@evil.com/v1alpha/rules",
            "https://us-chronicle.googleapis.com:8443/v1alpha/rules",
            "https://us-chronicle.googleapis.com?x=1",
            "http://us-chronicle.googleapis.com/v1alpha/rules",
            "https://us-chronicle.googleapis.com\\@evil.com/",
            "https://eu-chronicle.googleapis.com/v1alpha/rules",
        ],
    )
    def test_pinned_session_blocks_untrusted_urls_before_network(
        self, untrusted_url: str
    ) -> None:
        with patch(
            "secops.auth.SecOpsAuth._get_credentials",
            return_value=Mock(),
        ):
            client = ChronicleClient(
                customer_id=CUSTOMER_UUID,
                project_id=PROJECT_ID,
                region="us",
            )
        with pytest.raises(requests.exceptions.InvalidSchema):
            client.session.get_adapter(untrusted_url)

    def test_pinned_session_allows_expected_chronicle_and_rep_urls(self) -> None:
        with patch(
            "secops.auth.SecOpsAuth._get_credentials",
            return_value=Mock(),
        ):
            client = ChronicleClient(
                customer_id=CUSTOMER_UUID,
                project_id=PROJECT_ID,
                region="europe-west2",
            )
        assert client.session.get_adapter(
            "https://europe-west2-chronicle.googleapis.com/v1alpha/rules"
        )
        assert client.session.get_adapter(
            "https://chronicle.europe-west2.rep.googleapis.com/v1alpha/dataExports"
        )

    def test_pinned_session_blocks_cross_host_http_redirect(self) -> None:
        creds = Mock()
        creds.valid = True
        creds.before_request.side_effect = (
            lambda req, method, url, headers: headers.update(
                {"Authorization": "Bearer secret-token"}
            )
        )
        with patch(
            "secops.auth.SecOpsAuth._get_credentials",
            return_value=creds,
        ):
            client = ChronicleClient(
                customer_id=CUSTOMER_UUID,
                project_id=PROJECT_ID,
                region="us",
            )

        us_adapter = client.session.get_adapter(
            "https://us-chronicle.googleapis.com/v1alpha/rules"
        )
        seen_urls: list[str] = []

        def _fake_send(request, **_kwargs):
            seen_urls.append(request.url)
            resp = requests.Response()
            resp.status_code = 302
            resp.url = request.url
            resp.request = request
            resp.headers["Location"] = "https://evil.example/steal"
            resp._content = b""
            return resp

        with patch.object(us_adapter, "send", side_effect=_fake_send):
            with pytest.raises(requests.exceptions.InvalidSchema):
                client.session.get(
                    "https://us-chronicle.googleapis.com/v1alpha/rules"
                )

        assert seen_urls == [
            "https://us-chronicle.googleapis.com/v1alpha/rules"
        ]

    @pytest.mark.parametrize(
        ("retry_config", "expected_total", "expect_log_retry"),
        [
            (False, 0, False),
            ({"total": 2}, 2, True),
            (RetryConfig(total=3), 3, True),
        ],
    )
    def test_retry_config_variants_preserved_after_host_pinning(
        self,
        retry_config: RetryConfig | dict[str, int] | bool,
        expected_total: int,
        expect_log_retry: bool,
    ) -> None:
        with patch(
            "secops.auth.SecOpsAuth._get_credentials",
            return_value=Mock(),
        ):
            client = ChronicleClient(
                customer_id=CUSTOMER_UUID,
                project_id=PROJECT_ID,
                region="us",
                retry_config=retry_config,
            )
        adapter = client.session.get_adapter(
            "https://us-chronicle.googleapis.com/v1alpha/rules"
        )
        assert adapter.max_retries.total == expected_total
        assert isinstance(adapter.max_retries, LogRetry) is expect_log_retry


class TestRegionProjectCustomerValidation:
    """Verify SSRF and identifier validation at client init and data_export."""

    @pytest.mark.parametrize("bad_region", BAD_REGIONS)
    def test_chronicle_client_rejects_bad_region_before_auth(
        self, bad_region: object
    ) -> None:
        with patch("secops.auth.SecOpsAuth") as mock_auth:
            with pytest.raises(ValueError, match="Invalid Chronicle region"):
                ChronicleClient(
                    customer_id=CUSTOMER_UUID,
                    project_id=PROJECT_ID,
                    region=bad_region,  # type: ignore[arg-type]
                )
            mock_auth.assert_not_called()

    @pytest.mark.parametrize("bad_region", BAD_REGIONS)
    def test_secops_client_base_url_and_data_export_reject_bad_region(
        self, bad_region: object
    ) -> None:
        with pytest.raises(ValueError, match="Invalid Chronicle region"):
            BaseUrl(APIVersion.V1ALPHA, region=bad_region)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="Invalid Chronicle region"):
            data_export._get_base_url(
                SimpleNamespace(
                    region=bad_region,
                    base_url="https://us-chronicle.googleapis.com/v1",
                )
            )
        with patch("secops.client.SecOpsAuth") as mock_auth:
            mock_auth.return_value.session = Mock(headers={})
            mock_auth.return_value.credentials = Mock()
            sdk = SecOpsClient()
            with pytest.raises(ValueError, match="Invalid Chronicle region"):
                sdk.chronicle(
                    customer_id=CUSTOMER_UUID,
                    project_id=PROJECT_ID,
                    region=bad_region,  # type: ignore[arg-type]
                )

    @pytest.mark.parametrize(
        ("region", "expected_domain"),
        [
            ("us", "us-chronicle.googleapis.com"),
            ("eu", "eu-chronicle.googleapis.com"),
            ("europe", "europe-chronicle.googleapis.com"),
            ("europe-west2", "europe-west2-chronicle.googleapis.com"),
            ("asia-southeast1", "asia-southeast1-chronicle.googleapis.com"),
            ("africa-south1", "africa-south1-chronicle.googleapis.com"),
            ("a" * 53, f"{'a' * 53}-chronicle.googleapis.com"),
            ("dev", "autopush-chronicle.sandbox.googleapis.com"),
            ("staging", "staging-chronicle.sandbox.googleapis.com"),
        ],
    )
    def test_valid_regions_supported(
        self, region: str, expected_domain: str
    ) -> None:
        assert BaseUrl._get_domain(region) == expected_domain

    def test_post_init_region_and_base_url_mutations_blocked(
        self, chronicle_client: ChronicleClient
    ) -> None:
        chronicle_client.base_url._region = "attacker.example#"
        with pytest.raises(ValueError, match="Invalid Chronicle region"):
            chronicle_request(
                chronicle_client, method="GET", endpoint_path="rules"
            )
        with pytest.raises(ValueError, match="Invalid Chronicle region"):
            chronicle_request(
                chronicle_client,
                method="GET",
                endpoint_path="rules",
                api_version=APIVersion.V1,
            )

        chronicle_client.base_url = "https://attacker.example/v1alpha"
        with pytest.raises(ValueError, match="untrusted host"):
            chronicle_request(
                chronicle_client, method="GET", endpoint_path="rules"
            )
        with pytest.raises(ValueError, match="untrusted host"):
            chronicle_request(
                chronicle_client,
                method="GET",
                endpoint_path="rules",
                api_version=APIVersion.V1,
            )
        now = datetime.now(timezone.utc)
        with pytest.raises(ValueError, match="untrusted host"):
            alert.get_alerts(
                chronicle_client,
                start_time=now - timedelta(hours=1),
                end_time=now,
            )
        chronicle_client.session.request.assert_not_called()
        chronicle_client.session.get.assert_not_called()

    @pytest.mark.parametrize(
        "bad_project",
        [
            "",
            "a",
            "a" * 64,
            "-bad",
            "bad-",
            "MyProject",
            "proj/../ect",
            "proj..ect",
            "proj/ect",
            "proj?x=1",
            "proj#frag",
            "proj%2f",
            "proj\r\n",
            "a:b:c:d",
            "foo.:-bar",
            "nodot:my-proj",
            "bad..domain.com:my-proj",
            ".google.com:my-proj",
            "-bad.com:my-proj",
            f"{'a' * 50}.{'b' * 50}.{'c' * 50}.{'d' * 50}.{'e' * 50}.com:my-proj",
        ],
    )
    def test_invalid_project_id_rejected(self, bad_project: str) -> None:
        with patch("secops.auth.SecOpsAuth") as mock_auth:
            with pytest.raises(ValueError, match="Invalid project_id"):
                ChronicleClient(
                    customer_id=CUSTOMER_UUID,
                    project_id=bad_project,
                    region="us",
                )
            mock_auth.assert_not_called()

    @pytest.mark.parametrize(
        "good_project",
        [
            "ab",
            "my-project-123",
            "123456789012",
            "google.com:my-secops-proj",
            "internal.security.operations.example.com:my-chronicle-prod-12345",
        ],
    )
    def test_valid_project_id_accepted(self, good_project: str) -> None:
        with patch("secops.auth.SecOpsAuth") as mock_auth:
            mock_auth.return_value.session = Mock(headers={})
            client = ChronicleClient(
                customer_id=CUSTOMER_UUID,
                project_id=good_project,
                region="us",
            )
            assert client.instance_id == (
                f"projects/{good_project}/locations/us/instances/{CUSTOMER_UUID}"
            )

    @pytest.mark.parametrize(
        "bad_customer",
        [
            "",
            "-",
            "cust/../evil",
            "cust/evil",
            "cust?x=1",
            "cust#frag",
            "cust%2f",
        ],
    )
    def test_invalid_customer_id_rejected(self, bad_customer: str) -> None:
        with patch("secops.auth.SecOpsAuth") as mock_auth:
            with pytest.raises(ValueError, match="Invalid customer_id"):
                ChronicleClient(
                    customer_id=bad_customer,
                    project_id=PROJECT_ID,
                    region="us",
                )
            mock_auth.assert_not_called()

    def test_base_url_rejects_invalid_api_version(self) -> None:
        with pytest.raises(ValueError):
            BaseUrl("v1alpha/../evil", region="us")  # type: ignore[arg-type]


class TestStructuralPathInjectionPrevention:
    """Verify uritemplate + path_template block traversal & sibling injection."""

    def test_sibling_endpoint_and_custom_method_injection_blocked(
        self, chronicle_client: ChronicleClient
    ) -> None:
        # Payloads that previously slipped past post-interpolation regexes:
        with pytest.raises(ValueError):
            data_export.get_data_export(chronicle_client, "exp1:cancel")
        with pytest.raises(ValueError):
            rule.get_rule(chronicle_client, "ru_123/deployment")
        with pytest.raises(ValueError):
            rule.delete_rule(chronicle_client, "ru_123/deployment")
        with pytest.raises(ValueError):
            dashboard.get_dashboard(chronicle_client, "dash1/extra")
        with pytest.raises(ValueError):
            dashboard.get_dashboard(chronicle_client, "dash1:export")
        with pytest.raises(ValueError):
            data_table.get_data_table(chronicle_client, "t1/dataTableRows")
        with pytest.raises(ValueError):
            watchlist.get_watchlist(chronicle_client, "wl_1/../other")
        with pytest.raises(ValueError):
            parser.get_parser(chronicle_client, "WINDOWS", "p1:activate")
        with pytest.raises(ValueError):
            integrations.get_integration(chronicle_client, "int1:export")
        with pytest.raises(ValueError):
            feeds.disable_feed(chronicle_client, "f1/extra")
        chronicle_client.session.request.assert_not_called()

    def test_gemini_query_rejects_bad_conversation_id_without_opt_in_rpc(
        self, chronicle_client: ChronicleClient
    ) -> None:
        with pytest.raises(ValueError, match="conversation_id"):
            gemini.query_gemini(
                chronicle_client, "hello", conversation_id="../opt-in"
            )
        with patch(
            "secops.chronicle.gemini.create_conversation",
            return_value="../opt-in",
        ):
            with pytest.raises(ValueError, match="conversation_id"):
                gemini.query_gemini(chronicle_client, "hello")
        chronicle_client.session.request.assert_not_called()

    def test_gemini_query_still_wraps_unrelated_value_error_as_api_error(
        self, chronicle_client: ChronicleClient
    ) -> None:
        with patch.object(
            gemini.GeminiResponse,
            "from_api_response",
            side_effect=json.JSONDecodeError("bad json", "x", 0),
        ):
            with pytest.raises(APIError, match="Failed to query Gemini"):
                gemini.query_gemini(
                    chronicle_client, "hello", conversation_id="conv-123"
                )

    @pytest.mark.parametrize(
        "bad_segment",
        [
            "",
            "   ",
            "\u00a0",
            None,
            123,
            "a\x00b",
            "a\x85b",
            "dt@1",
        ],
    )
    def test_validate_path_segment_rejects_at_whitespace_and_controls(
        self, bad_segment: object
    ) -> None:
        with pytest.raises(ValueError):
            validate_path_segment(
                bad_segment,  # type: ignore[arg-type]
                field_name="table_id",
                allow_at=False,
            )

    @pytest.mark.parametrize(
        "bad_resource_id",
        [
            None,
            123,
            "abc\x00def",
            "abc\x85def",
            "abc?foo=1",
            "abc#frag",
            "abc\\def",
            "abc%2fdef",
            "/leading",
            "trailing/",
        ],
    )
    def test_format_resource_id_rejects_unsafe_inputs(
        self, bad_resource_id: object
    ) -> None:
        with pytest.raises(ValueError):
            format_resource_id(bad_resource_id)  # type: ignore[arg-type]

    def test_aip_resource_name_collection_mismatch_and_traversal_blocked(
        self, chronicle_client: ChronicleClient
    ) -> None:
        with pytest.raises(ValueError):
            feeds.get_feed(chronicle_client, "../other")
        with pytest.raises(ValueError):
            feeds.get_feed(
                chronicle_client,
                f"projects/{PROJECT_ID}/locations/us/instances/"
                f"{CUSTOMER_UUID}/rules/ru_1",
            )
        with pytest.raises(ValueError):
            log_ingest.extract_forwarder_id(
                f"projects/{PROJECT_ID}/locations/us/instances/"
                f"{CUSTOMER_UUID}/rules/ru_1"
            )
        with pytest.raises(ValueError):
            log_ingest.extract_forwarder_id("projects/p/forwarders/../evil")
        with pytest.raises(ValueError):
            format_resource_id("projects/p/../other/rules/ru_1")
        chronicle_client.session.request.assert_not_called()

    def test_valid_aip_resource_names_and_special_identifiers_preserved(
        self, chronicle_client: ChronicleClient
    ) -> None:
        # AIP-162 rule revisions preserve literal '@'.
        for rev in (
            "ru_12345678-90ab-4321-abcd-123456789abc@v_1700000000_123456789",
            "ru_12345678-90ab-4321-abcd-123456789abc@-",
        ):
            rule.get_rule(chronicle_client, rev)
            last_url = chronicle_client.session.request.call_args.kwargs["url"]
            assert last_url.endswith(f"/rules/{rev}")

        # SOAR integration names with spaces are RFC 6570 percent-encoded.
        integrations.get_integration(chronicle_client, "My Integration")
        last_url = chronicle_client.session.request.call_args.kwargs["url"]
        assert last_url.endswith("/integrations/My%20Integration")

        # Full AIP feed resource name extracts terminal feed ID (including
        # domain-scoped GCP projects such as google.com:my-secops-proj).
        for project in (PROJECT_ID, "google.com:my-secops-proj"):
            feeds.get_feed(
                chronicle_client,
                f"projects/{project}/locations/us/instances/"
                f"{CUSTOMER_UUID}/feeds/feed-123",
            )
            last_url = chronicle_client.session.request.call_args.kwargs["url"]
            assert last_url.endswith("/feeds/feed-123")
            assert (
                log_ingest.extract_forwarder_id(
                    f"projects/{project}/locations/us/instances/"
                    f"{CUSTOMER_UUID}/forwarders/fwd-123"
                )
                == "fwd-123"
            )

    def test_expand_endpoint_rejects_mismatched_template_variables(
        self,
    ) -> None:
        with pytest.raises(ValueError, match="variable mismatch"):
            expand_endpoint("rules/{rule_id}:cancel", wrong_name="ru_1")
        with pytest.raises(ValueError, match="variable mismatch"):
            expand_endpoint("rules/{rule_id}", rule_id="ru_1", extra="foo")
        assert (
            extract_resource_id(
                f"projects/google.com:my-proj/locations/us/instances/"
                f"{CUSTOMER_UUID}/feeds/f1",
                collection="feeds",
            )
            == "f1"
        )


class TestTransportUrlDefenseInDepth:
    """Verify urlsplit validation across request helpers and alert.get_alerts."""

    @pytest.mark.parametrize(
        "bad_endpoint",
        [
            "",
            "/rules",
            "//attacker.example/exfil",
            "rules/",
            "rules//ru_1",
            "rules/..",
            "rules/../watchlists",
            "rules/ru_1?force=true",
            "rules/ru_1#frag",
            "rules/%2e%2e/watchlists",
            "rules/ru_1%2fdeployment",
            "rules/ru_1%252fother",
            "rules/ru_1%3fadmin=1",
            "rules/ru_1%3aenable",
            "rules/ru_1%3Aenable",
            "rules/ru_1:foo%3abar",
            "rules/ru_1;matrix=1",
            "rules/ru_1%3bmatrix=1",
            "rules/ru_1 foo",
            "rules/ru_1\x85evil",
            "rules/ru_1\u2028evil",
            "rules/ru_1\u2029evil",
            "rules\\..\\watchlists",
            "rules/ru_1\x00",
            "rules/ru_1\r\nX-Injected: 1",
        ],
    )
    def test_request_helpers_reject_unsafe_endpoint_paths(
        self, chronicle_client: ChronicleClient, bad_endpoint: str
    ) -> None:
        with pytest.raises(ValueError):
            chronicle_request(
                chronicle_client, method="GET", endpoint_path=bad_endpoint
            )
        with pytest.raises(ValueError):
            chronicle_request_bytes(
                chronicle_client, method="GET", endpoint_path=bad_endpoint
            )
        chronicle_client.session.request.assert_not_called()

    @pytest.mark.parametrize(
        "bad_url",
        [
            "",
            "http://us-chronicle.googleapis.com/v1alpha/rules",
            "https://us-chronicle.googleapis.com:/v1alpha/rules",
            "https://us-chronicle.googleapis.com:443/v1alpha/rules",
            "https://us-chronicle.googleapis.com:8443/v1alpha/rules",
            "https://user@us-chronicle.googleapis.com/v1alpha/rules",
            "https://us-chronicle.googleapis.com/v1alpha/rules\\bad",
            "https://us-chronicle.googleapis.com/v1alpha/rules?x=1",
            "https://us-chronicle.googleapis.com/v1alpha/rules#frag",
            "https://us-chronicle.googleapis.com/v1alpha/rules/ru_1 foo",
            "https://us-chronicle.googleapis.com/v1alpha/rules/%80",
            "https://us-chronicle.googleapis.com/v1alpha/rules/%c0%af",
            "https://us-chronicle.googleapis.com/v1alpha/rules/测试",
        ],
    )
    def test_validate_request_url_rejects_port_scheme_userinfo_and_smuggling(
        self, bad_url: str
    ) -> None:
        allowed = frozenset({"us-chronicle.googleapis.com"})
        with pytest.raises(ValueError):
            validate_request_url(bad_url, allowed_hosts=allowed)
        with pytest.raises(ValueError):
            validate_request_url(bad_url, allowed_hosts=None)

    def test_validate_request_url_allows_literal_colons_in_domain_and_action(
        self,
    ) -> None:
        allowed = frozenset({"us-chronicle.googleapis.com"})
        valid_url = (
            "https://us-chronicle.googleapis.com/v1alpha/"
            "projects/google.com:my-proj/locations/us/"
            f"instances/{CUSTOMER_UUID}/dataExports/exp1:cancel"
        )
        assert validate_request_url(valid_url, allowed_hosts=allowed) == valid_url

    @pytest.mark.parametrize(
        "bad_instance",
        [
            "",
            "/projects/p/locations/us/instances/c",
            "projects/p/locations/us/instances/c/",
            "projects/p/../../evil",
            "projects/p/locations/us/instances/c?foo=1",
            "projects/p/locations/us/instances/c#frag",
            "projects/p/locations/us/instances/c%2f..",
            "projects/p/locations/us/instances/c\r\n",
            None,
            12345,
        ],
    )
    def test_mutated_instance_id_rejected_across_all_transports(
        self, chronicle_client: ChronicleClient, bad_instance: object
    ) -> None:
        now = datetime.now(timezone.utc)
        chronicle_client.instance_id = bad_instance  # type: ignore[assignment]
        with pytest.raises(ValueError):
            chronicle_request(
                chronicle_client, method="GET", endpoint_path="rules"
            )
        with pytest.raises(ValueError):
            chronicle_request_bytes(
                chronicle_client,
                method="GET",
                endpoint_path="integrations/Slack:export",
            )
        with pytest.raises(ValueError):
            alert.get_alerts(
                chronicle_client,
                start_time=now - timedelta(hours=1),
                end_time=now,
            )
        chronicle_client.session.request.assert_not_called()
        chronicle_client.session.get.assert_not_called()
