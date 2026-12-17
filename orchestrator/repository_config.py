"""Operator-owned repository registration shared by the API and worker."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from workers.base import WorkerType

REPOSITORY_CONFIG_ENV = "CODE_AGENT_REPOSITORY_CONFIG"
_GITHUB_HTTPS_REPO = re.compile(
    r"https://github\.com/([a-zA-Z0-9][\w-]*/[\w.][\w.-]*?)(?:\.git)?", re.ASCII
)
RepoKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
InstallationID = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]*$")]


class RepositoryRegistration(BaseModel):
    """A repo URL and its explicitly enabled workspace and GitHub capabilities."""

    model_config = ConfigDict(extra="forbid", strict=True)

    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    managed_codex: bool = False
    pip_requirements: bool = False
    github_app_installation_id: InstallationID | None = None

    @property
    def github_slug(self) -> str | None:
        match = _GITHUB_HTTPS_REPO.fullmatch(self.url)
        return match[1].lower() if match else None

    @model_validator(mode="after")
    def validate_github_capabilities(self) -> Self:
        if self.github_slug is None and (
            self.managed_codex or self.pip_requirements or self.github_app_installation_id
        ):
            raise ValueError("Repository capabilities require a canonical GitHub HTTPS clone URL")
        return self


class RepositoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    primary_worker: WorkerType | None = None
    repos: dict[RepoKey, RepositoryRegistration] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_unique_github_repos(self) -> Self:
        slugs = [repo.github_slug for repo in self.repos.values() if repo.github_slug is not None]
        if len(slugs) != len(set(slugs)):
            raise ValueError("Register each GitHub repository under a single repo key")
        return self

    def github_app_installations(self) -> dict[str, str]:
        return {
            slug: repo.github_app_installation_id
            for repo in self.repos.values()
            if (slug := repo.github_slug) is not None
            and repo.github_app_installation_id is not None
        }

    def managed_codex_patterns(self) -> list[str]:
        return [
            rf"\Ahttps://github\.com/(?i:{re.escape(slug)})(?:\.git)?\Z"
            for repo in self.repos.values()
            if repo.managed_codex and (slug := repo.github_slug) is not None
        ]


def load_repository_config(env: Mapping[str, str] | None = None) -> RepositoryConfig:
    values = env if env is not None else os.environ
    raw = values.get(REPOSITORY_CONFIG_ENV, "").strip()
    return RepositoryConfig.model_validate_json(raw) if raw else RepositoryConfig()
