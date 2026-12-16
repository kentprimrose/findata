"""Load and validate safe, non-secret phase-one configuration."""

import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    """Reject unknown settings and implicit type conversions."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ModelRoute(StrictModel):
    """An explicitly selected native model route."""

    model: str = Field(min_length=1)
    harness: str = Field(min_length=1)
    effort: str = "high"
    enabled: bool = True


class Settings(StrictModel):
    """Validated settings; phase one cannot authorize live operations."""

    timezone: str = "America/Chicago"
    incremental_ai_budget_usd: float = Field(default=0.0, ge=0)
    broker_enabled: bool = False
    remote_mcp_enabled: bool = False
    models: dict[str, ModelRoute] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_phase_one(self) -> Settings:
        """Enforce the synthetic-only phase-one boundary."""
        if self.incremental_ai_budget_usd != 0:
            raise ValueError("phase one requires zero incremental AI spending")
        if self.broker_enabled or self.remote_mcp_enabled:
            raise ValueError("phase one permits no broker or remote MCP access")
        if self.timezone != "America/Chicago":
            raise ValueError("phase one schedule must use America/Chicago")
        return self


def load_settings(path: Path) -> Settings:
    """Read TOML from an explicit path and validate it before use."""
    with path.open("rb") as source:
        return Settings.model_validate(tomllib.load(source))


def main() -> None:
    """Validate a TOML file supplied on the command line."""
    import argparse

    parser = argparse.ArgumentParser(description="Validate phase-one settings")
    parser.add_argument("path", type=Path, help="Path to a phase-one TOML file")
    args = parser.parse_args()
    load_settings(args.path)
    print("Phase-one configuration is valid (synthetic mode only).")
