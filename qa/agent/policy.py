"""Execution policy for the bounded QA Agent."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EnvironmentPolicy:
    name: str
    remote: bool
    allowed_suites: tuple[str, ...]


POLICIES = {
    "local": EnvironmentPolicy("local", False, ("all", "api", "ui", "e2e", "smoke")),
    "test": EnvironmentPolicy("test", True, ("smoke",)),
    "production": EnvironmentPolicy("production", True, ("smoke",)),
}


def get_policy(environment: str) -> EnvironmentPolicy:
    try:
        return POLICIES[environment]
    except KeyError as exc:
        raise ValueError(f"Unknown QA environment: {environment}") from exc


def validate_suite(environment: str, suite: str) -> None:
    policy = get_policy(environment)
    if suite not in policy.allowed_suites:
        allowed = ", ".join(policy.allowed_suites)
        raise PermissionError(f"{environment} only allows: {allowed}")
