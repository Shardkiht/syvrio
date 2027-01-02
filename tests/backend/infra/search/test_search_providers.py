"""搜索供应商错误契约：非 2xx 一律失败且不泄漏上游响应体与 API Key。"""

from __future__ import annotations

import httpx
import pytest

from syvrio.backend.modules.search.models import (
    ProviderError,
    ProviderErrorKind,
)
from syvrio.backend.modules.search.service.http_client import JsonApiClient

pytestmark = pytest.mark.search

KEY = "test-key-placeholder"


def _client(handler, **kwargs) -> JsonApiClient:
    return JsonApiClient(
        "probe",
        "https://api.example.com",
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        **kwargs,
    )


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, ProviderErrorKind.AUTH),
        (403, ProviderErrorKind.AUTH),
        (402, ProviderErrorKind.QUOTA),
        (429, ProviderErrorKind.RATE_LIMIT),
        (500, ProviderErrorKind.UNAVAILABLE),
        # 非 2xx 一律失败：400/404/408/422 与 3xx 重定向不得当成功响应返回。
        (308, ProviderErrorKind.BAD_RESPONSE),
        (400, ProviderErrorKind.BAD_RESPONSE),
        (404, ProviderErrorKind.BAD_RESPONSE),
        (408, ProviderErrorKind.BAD_RESPONSE),
        (422, ProviderErrorKind.BAD_RESPONSE),
        (418, ProviderErrorKind.BAD_RESPONSE),
    ],
)
def test_status_codes_map_to_failure_kinds_without_leaking_body(status, kind):
    client = _client(lambda request: httpx.Response(status, json={"secret": "x"}))
    with pytest.raises(ProviderError) as caught:
        client.post_json("/x", {}, {})
    assert caught.value.kind == kind
    # 不把上游响应体带进异常（可能包含不该进会话的内容）。
    assert "secret" not in caught.value.detail


def test_api_key_never_appears_in_error_details():
    client = _client(lambda request: httpx.Response(401, json={}))
    with pytest.raises(ProviderError) as caught:
        client.post_json("/x", {}, {"Authorization": f"Bearer {KEY}"})
    assert KEY not in str(caught.value) and KEY not in caught.value.detail
