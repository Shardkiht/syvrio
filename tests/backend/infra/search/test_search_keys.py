"""联网搜索设置：Key 管理、暂停恢复与额度刷新。"""

from __future__ import annotations

import pytest

from syvrio.backend.infra.config import SearchRouting
from syvrio.backend.modules.search.models import (
    ProviderError,
    ProviderErrorKind,
    QuotaSnapshot,
    SearchSettingsError,
)
from syvrio.backend.modules.search.service.settings import MAX_KEY_LENGTH
from tests.support.search_settings import (
    ALL_KEYS,
    CLOUD,
    NOW,
    Probes,
    Rig,
    Source,
    local_search,
)

pytestmark = pytest.mark.search

CLOUD_IDS = sorted(CLOUD)
OPTIONAL = ("anysearch", "parallel_mcp")
REQUIRED = ("tavily", "exa", "you")
MALFORMED = {
    "empty": "",
    "blank": "   ",
    "too_long": "k" * (MAX_KEY_LENGTH + 1),
    "nul": "a\x00b",
    "tab": "a\tb",
    "newline": "a\nb",
}


@pytest.fixture(autouse=True)
def probes(monkeypatch) -> Probes:
    return Probes(monkeypatch)


def quota_pause(name: str) -> ProviderError:
    """路由会据此写入暂停记录的额度错误。"""
    return ProviderError(
        name, ProviderErrorKind.QUOTA, "exhausted", pause_reason="quota", resume_at=NOW + 60
    )


# ---------- 保存 Key ----------


@pytest.mark.parametrize("name", ["tavily", "anysearch"])
def test_set_key_stores_the_stripped_key_and_clears_a_pause(tmp_path, name):
    rig = Rig(tmp_path / name, search=local_search(providers=[name]), fetch=(name,))
    rig.pauses.note_error(name, quota_pause(name))
    assert rig.by_id()[name].paused

    view = rig.service.set_key(name, f"  {ALL_KEYS[CLOUD[name]]}  \n")

    assert rig.keys == {CLOUD[name]: ALL_KEYS[CLOUD[name]]}
    assert view == rig.service.view()
    item = rig.by_id(view)[name]
    assert (item.has_key, item.auth_mode, item.paused, item.resume_at) == (True, "key", False, None)
    # 视图只有 has_key 布尔量，任何字段都不带 Key 本身。
    assert ALL_KEYS[CLOUD[name]] not in repr(view)


@pytest.mark.parametrize("name", ["open_websearch", "searxng", "nope"])
def test_set_key_refuses_providers_without_a_key_slot(tmp_path, name):
    rig = Rig(tmp_path)
    with pytest.raises(SearchSettingsError) as info:
        rig.service.set_key(name, "synthetic-key")
    assert (info.value.reason, info.value.provider) == ("key_not_supported", name)
    assert rig.keys == {}


# 校验逻辑与供应商无关：tavily 覆盖全部非法形态，其余供应商各留一个代表组合，
# 不再跑「非法形态 × 供应商」的全排列。
@pytest.mark.parametrize(
    ("name", "key"),
    [("tavily", value) for value in MALFORMED.values()]
    + [(name, MALFORMED["nul"]) for name in CLOUD_IDS if name != "tavily"],
)
def test_set_key_rejects_malformed_keys_without_saving(tmp_path, name, key):
    rig = Rig(tmp_path)
    with pytest.raises(SearchSettingsError) as info:
        rig.service.set_key(name, key)
    # detail 只带长度上限，供入口层拼提示；不回显 Key。
    assert (info.value.reason, info.value.provider) == ("invalid_key", name)
    assert info.value.detail == str(MAX_KEY_LENGTH)
    assert rig.keys == {}


def test_set_key_accepts_a_key_at_the_length_limit(tmp_path):
    rig = Rig(tmp_path)
    rig.service.set_key("tavily", f"\n {'k' * MAX_KEY_LENGTH} ")
    assert rig.keys == {"TAVILY_API_KEY": "k" * MAX_KEY_LENGTH}


def test_failed_key_save_reports_the_fault_and_keeps_the_pause(tmp_path):
    rig = Rig(tmp_path, search=local_search(providers=["tavily"]), fetch=("tavily",))
    rig.pauses.note_error("tavily", quota_pause("tavily"))
    rig.fail_save = True
    with pytest.raises(SearchSettingsError) as info:
        rig.service.set_key("tavily", "synthetic-tavily")
    assert (info.value.reason, info.value.provider) == ("key_save_failed", "tavily")
    assert "tavily" not in rig.keys
    assert rig.by_id()["tavily"].paused


# ---------- 删除 Key ----------


@pytest.mark.parametrize("name", OPTIONAL)
def test_removing_an_optional_key_keeps_the_provider_routed(tmp_path, name):
    rig = Rig(tmp_path / name, ALL_KEYS, search=local_search(providers=[name]), fetch=(name,))
    rig.pauses.note_error(name, quota_pause(name))

    update = rig.service.remove_key(name)

    assert CLOUD[name] not in rig.keys
    assert update.warm_daemon is False
    assert (update.view.search_providers, update.view.fetch_providers) == ([name], [name])
    item = rig.by_id(update.view)[name]
    # 可选 Key 的供应商回到匿名模式。
    assert (item.has_key, item.auth_mode, item.paused) == (False, "anonymous", False)
    assert rig.saved == []


@pytest.mark.parametrize("name", REQUIRED)
def test_removing_a_required_key_drops_the_provider_from_routing(tmp_path, name):
    rig = Rig(tmp_path / name, ALL_KEYS, search=local_search(providers=[name]), fetch=(name,))
    update = rig.service.remove_key(name)
    assert CLOUD[name] not in rig.keys
    # 搜索至少留一家，由默认路由接上；抓取允许为空。
    assert (update.view.search_providers, update.view.fetch_providers) == (["open_websearch"], [])
    assert rig.saved == [SearchRouting(True, ["open_websearch"], [])]
    assert update.warm_daemon is False

    # auto_start 开启时，默认路由让 open-websearch 第一次进入路由，应提示预热。
    warm = Rig(
        tmp_path / f"{name}-warm",
        ALL_KEYS,
        search=local_search(providers=[name], auto_start=True),
        fetch=(),
    )
    warm_update = warm.service.remove_key(name)
    assert (warm_update.warm_daemon, warm.saved) == (
        True,
        [SearchRouting(True, ["open_websearch"], [])],
    )


def test_removing_a_key_keeps_search_disabled(tmp_path):
    rig = Rig(
        tmp_path,
        ALL_KEYS,
        search=local_search(enabled=False, providers=["tavily"]),
        fetch=("tavily",),
    )
    update = rig.service.remove_key("tavily")
    assert (update.view.enabled, update.warm_daemon) == (False, False)
    assert rig.saved == [SearchRouting(False, ["open_websearch"], [])]


def test_removing_a_key_falls_back_to_the_default_routing_when_the_rest_is_unusable(tmp_path):
    # 手工编辑的配置里残留了另一家缺 Key 的必需项：整组路由回到默认。
    rig = Rig(
        tmp_path,
        {"TAVILY_API_KEY": "synthetic-tavily"},
        search=local_search(providers=["tavily", "exa"]),
        fetch=("tavily", "exa"),
    )
    update = rig.service.remove_key("tavily")
    assert (update.view.search_providers, update.view.fetch_providers) == (
        ["open_websearch"],
        ["open_websearch"],
    )
    assert rig.saved == [SearchRouting(True, ["open_websearch"], ["open_websearch"])]


def test_removing_an_unrouted_or_absent_key_only_touches_the_credential_store(tmp_path):
    rig = Rig(tmp_path, ALL_KEYS)
    update = rig.service.remove_key("exa")
    assert "EXA_API_KEY" not in rig.keys
    assert (update.view.search_providers, update.view.fetch_providers) == (
        ["open_websearch"],
        ["open_websearch"],
    )
    assert (update.warm_daemon, rig.saved) == (False, [])

    absent = Rig(tmp_path / "absent")
    update = absent.service.remove_key("tavily")
    assert (update.warm_daemon, absent.saved) == (False, [])


@pytest.mark.parametrize("name", ["open_websearch", "searxng", "nope"])
def test_removing_a_key_refuses_providers_without_a_key_slot(tmp_path, name):
    with pytest.raises(SearchSettingsError) as info:
        Rig(tmp_path).service.remove_key(name)
    assert (info.value.reason, info.value.provider) == ("key_not_supported", name)


def test_failed_key_delete_reports_the_fault_and_changes_nothing_else(tmp_path):
    rig = Rig(tmp_path, ALL_KEYS, search=local_search(providers=["tavily"]), fetch=("tavily",))
    rig.pauses.note_error("tavily", quota_pause("tavily"))
    rig.fail_delete = True
    with pytest.raises(SearchSettingsError) as info:
        rig.service.remove_key("tavily")
    assert (info.value.reason, info.value.provider) == ("key_delete_failed", "tavily")
    assert rig.keys["TAVILY_API_KEY"] == "synthetic-tavily"
    assert rig.by_id()["tavily"].paused
    assert rig.saved == []


# ---------- 暂停恢复与额度刷新 ----------


def test_resume_clears_the_pause_of_a_routed_provider(tmp_path):
    rig = Rig(tmp_path, ALL_KEYS, search=local_search(providers=["tavily", "open_websearch"]))
    rig.pauses.note_error("tavily", quota_pause("tavily"))
    view = rig.service.resume("tavily")
    assert rig.by_id(view)["tavily"].paused is False
    assert rig.pauses.active() == {}
    # 恢复只动暂停记录，不改写路由。
    assert rig.saved == []


@pytest.mark.parametrize("method", ["resume", "refresh_quota"])
def test_unknown_provider_is_rejected(tmp_path, method):
    with pytest.raises(SearchSettingsError) as info:
        getattr(Rig(tmp_path).service, method)("nope")
    assert (info.value.reason, info.value.provider) == ("unknown_provider", "nope")


def test_reading_the_view_never_calls_an_official_quota_source(tmp_path):
    rig = Rig(tmp_path)
    source = Source("tavily", QuotaSnapshot("tavily", 1000, 896, None, "", "upstream", NOW))
    rig.quotas.register(source)
    assert rig.service.view().providers
    assert source.calls == 0


def test_refresh_quota_calls_only_a_registered_official_source(tmp_path):
    rig = Rig(tmp_path)
    source = Source("tavily", QuotaSnapshot("tavily", 1000, 896, None, "", "upstream", NOW))
    rig.quotas.register(source)

    item = rig.service.refresh_quota("tavily")

    assert (item.quota_supported, item.quota) == (True, source.snapshot)
    assert source.calls == 1
    # 没有登记官方接口的供应商：只回缓存，不访问上游。
    item = rig.service.refresh_quota("exa")
    assert (item.quota_supported, item.quota, source.calls) == (False, None, 1)


def test_refresh_quota_reports_an_upstream_fault_and_keeps_the_last_snapshot(tmp_path):
    rig = Rig(tmp_path)
    rig.quotas.note_headers("tavily", {"x-ratelimit-limit": "1000", "x-ratelimit-remaining": "900"})
    source = Source("tavily", error=RuntimeError("upstream down"))
    rig.quotas.register(source)
    with pytest.raises(SearchSettingsError) as info:
        rig.service.refresh_quota("tavily")
    assert (info.value.reason, info.value.provider) == ("quota_unavailable", "tavily")
    kept = rig.by_id()["tavily"].quota
    assert (kept.source, kept.limit, kept.remaining) == ("headers", 1000, 900)
