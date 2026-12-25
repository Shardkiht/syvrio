"""Tests for LLM token usage persistence and aggregation."""

from __future__ import annotations

import pytest

from syvrio.backend.infra.base.paths import SyvrioPaths
from syvrio.backend.infra.persistence.database import transaction
from syvrio.backend.infra.persistence.llm_usage import record_llm_usage, summarize_llm_usage


def _make_paths(tmp_path) -> SyvrioPaths:
    vault = tmp_path / "vault"
    runtime = tmp_path / "runtime"
    vault.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    return SyvrioPaths(vault_dir=vault, runtime_dir=runtime)


def test_llm_usage_degrades_gracefully_without_database(tmp_path):
    paths = _make_paths(tmp_path)
    # Should not raise and should not create the database file.
    record_llm_usage(
        paths,
        provider="openai",
        model="gpt-4o",
        source="chat",
        prompt_tokens=100,
        completion_tokens=50,
        day="2026-12-25",
    )
    assert not (paths.vault_dir / "syvrio.sqlite3").exists()
    summary = summarize_llm_usage(paths, range_name="month", today="2026-12-25")
    assert summary == {
        "range": "month",
        "total": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
        },
        "by_provider": [],
        "by_model": [],
        "by_source": [],
    }


def test_llm_usage_records_accumulates_and_filters_ranges(tmp_path):
    paths = _make_paths(tmp_path)
    with transaction(paths):
        pass

    # Today (2026-12-25)
    record_llm_usage(
        paths,
        provider="openai",
        model="gpt-4o",
        source="chat",
        prompt_tokens=100,
        completion_tokens=40,
        day="2026-12-25",
    )
    record_llm_usage(
        paths,
        provider="openai",
        model="gpt-4o",
        source="chat",
        prompt_tokens=50,
        completion_tokens=10,
        day="2026-12-25",
    )
    record_llm_usage(
        paths,
        provider="deepseek",
        model="deepseek-chat",
        source="distillation",
        prompt_tokens=200,
        completion_tokens=100,
        day="2026-12-25",
    )
    # Earlier this month (2026-12-03)
    record_llm_usage(
        paths,
        provider="openai",
        model="gpt-4o-mini",
        source="title",
        prompt_tokens=30,
        completion_tokens=20,
        day="2026-12-03",
    )
    # Previous month (2026-11-15)
    record_llm_usage(
        paths,
        provider="anthropic",
        model="claude-3-5",
        source="dream",
        prompt_tokens=400,
        completion_tokens=100,
        day="2026-11-15",
    )

    today_summary = summarize_llm_usage(paths, range_name="today", today="2026-12-25")
    assert today_summary["range"] == "today"
    assert today_summary["total"] == {
        "prompt_tokens": 350,
        "completion_tokens": 150,
        "total_tokens": 500,
        "requests": 3,
    }
    assert today_summary["by_provider"] == [
        {
            "provider": "deepseek",
            "prompt_tokens": 200,
            "completion_tokens": 100,
            "total_tokens": 300,
            "requests": 1,
        },
        {
            "provider": "openai",
            "prompt_tokens": 150,
            "completion_tokens": 50,
            "total_tokens": 200,
            "requests": 2,
        },
    ]
    assert today_summary["by_model"] == [
        {
            "provider": "deepseek",
            "model": "deepseek-chat",
            "prompt_tokens": 200,
            "completion_tokens": 100,
            "total_tokens": 300,
            "requests": 1,
        },
        {
            "provider": "openai",
            "model": "gpt-4o",
            "prompt_tokens": 150,
            "completion_tokens": 50,
            "total_tokens": 200,
            "requests": 2,
        },
    ]
    assert today_summary["by_source"] == [
        {
            "source": "distillation",
            "prompt_tokens": 200,
            "completion_tokens": 100,
            "total_tokens": 300,
            "requests": 1,
        },
        {
            "source": "chat",
            "prompt_tokens": 150,
            "completion_tokens": 50,
            "total_tokens": 200,
            "requests": 2,
        },
    ]

    month_summary = summarize_llm_usage(paths, range_name="month", today="2026-12-25")
    assert month_summary["total"] == {
        "prompt_tokens": 380,
        "completion_tokens": 170,
        "total_tokens": 550,
        "requests": 4,
    }

    all_summary = summarize_llm_usage(paths, range_name="all", today="2026-12-25")
    assert all_summary["total"] == {
        "prompt_tokens": 780,
        "completion_tokens": 270,
        "total_tokens": 1050,
        "requests": 5,
    }
    assert all_summary["by_provider"][0]["provider"] == "anthropic"


def test_llm_usage_rejects_unsupported_range(tmp_path):
    paths = _make_paths(tmp_path)
    with pytest.raises(ValueError):
        summarize_llm_usage(paths, range_name="year")
