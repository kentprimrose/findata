"""Tests for the synthetic-only phase-one contract."""

import asyncio
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import ValidationError

from findata.config import Settings, load_settings


def test_example_config() -> None:
    """The checked-in example validates without secrets."""
    settings = load_settings(Path("config/phase1.toml"))
    assert settings.incremental_ai_budget_usd == 0
    assert set(settings.models) == {"claude", "gpt", "gemini"}


@pytest.mark.parametrize(
    "value",
    [
        {"incremental_ai_budget_usd": 1.0},
        {"broker_enabled": True},
        {"remote_mcp_enabled": True},
        {"unknown": "bad"},
        {"broker_enabled": "false"},
    ],
)
def test_config_rejects_unsafe_values(value: dict) -> None:
    """Invalid settings fail closed."""
    with pytest.raises(ValidationError):
        Settings.model_validate(value)


def test_stdio_mcp_roundtrip() -> None:
    """A real MCP client discovers and calls the synthetic tool."""

    async def check() -> None:
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "findata.mcp_prototype"]
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["get_data_health"]
                result = await session.call_tool("get_data_health", {})
                assert not result.is_error
                assert result.structured_content["status"] == "synthetic"

    asyncio.run(check())
