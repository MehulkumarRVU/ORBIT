from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


KNOWN_TOOL_CATEGORIES = frozenset({"system", "desktop", "files", "developer", "utility"})
KNOWN_CAPABILITIES = frozenset({"task.plan", *(f"tool.category.{category}" for category in KNOWN_TOOL_CATEGORIES)})
AgentProviderPreference = Literal["local", "auto", "cloud"]


@dataclass(frozen=True, slots=True)
class AgentDefinition:
    agent_id: str
    display_name: str
    description: str
    role: str
    capabilities: frozenset[str]
    allowed_tool_categories: frozenset[str]
    provider_preference: AgentProviderPreference = "auto"
    preferred_model: str | None = None
    enabled: bool = True
    version: int = 1
    context_access: Literal["none"] = "none"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*", self.agent_id):
            raise ValueError("Agent ID must be a stable lowercase identifier.")
        if not self.display_name.strip() or len(self.display_name) > 80:
            raise ValueError("Agent display name must contain 1-80 characters.")
        if not self.description.strip() or len(self.description) > 500:
            raise ValueError("Agent description must contain 1-500 characters.")
        if not self.role.strip() or len(self.role) > 80:
            raise ValueError("Agent role must contain 1-80 characters.")
        if self.version < 1:
            raise ValueError("Agent registry version must be positive.")
        if self.provider_preference not in {"local", "auto", "cloud"}:
            raise ValueError("Agent provider preference is unsupported.")
        if not isinstance(self.enabled, bool):
            raise ValueError("Agent enabled state must be boolean.")
        if not isinstance(self.capabilities, frozenset) or not isinstance(self.allowed_tool_categories, frozenset):
            raise ValueError("Agent capabilities and tool categories must be immutable sets.")
        if not self.capabilities or not self.capabilities <= KNOWN_CAPABILITIES:
            raise ValueError("Agent capabilities contain an unknown or empty capability set.")
        if not self.allowed_tool_categories <= KNOWN_TOOL_CATEGORIES:
            raise ValueError("Agent tool categories contain an unknown category.")
        declared_categories = {
            value.removeprefix("tool.category.")
            for value in self.capabilities
            if value.startswith("tool.category.")
        }
        if not self.allowed_tool_categories <= declared_categories:
            raise ValueError("Every allowed tool category must have a matching capability declaration.")
        if self.preferred_model is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}", self.preferred_model):
            raise ValueError("Preferred model identifier is invalid.")
        if self.context_access != "none":
            raise ValueError("Agent context access must remain deny-by-default in this phase.")


@dataclass(frozen=True, slots=True)
class AgentExecutionContext:
    owner_id: str
    agent_id: str
    registry_version: int
    parent_execution_id: str | None
    task_id: str
    execution_id: str
    allowed_tool_categories: frozenset[str]
    provider_preference: AgentProviderPreference
    preferred_model: str | None
    context_access: Literal["none"] = "none"


@dataclass(frozen=True, slots=True)
class EffectiveAgentPermissions:
    capabilities: frozenset[str]
    allowed_tool_categories: frozenset[str]
    provider_preference: AgentProviderPreference


def intersect_agent_permissions(
    parent_capabilities: frozenset[str],
    parent_provider_preference: AgentProviderPreference,
    child: AgentDefinition,
) -> EffectiveAgentPermissions:
    """Reduce a child to capabilities and privacy routing allowed by its parent."""
    effective = parent_capabilities.intersection(child.capabilities)
    categories = frozenset(
        category for category in child.allowed_tool_categories
        if f"tool.category.{category}" in effective
    )
    if parent_provider_preference == "local" or child.provider_preference == "local":
        provider_preference: AgentProviderPreference = "local"
    elif parent_provider_preference == "cloud" and child.provider_preference == "cloud":
        provider_preference = "cloud"
    else:
        provider_preference = "auto"
    return EffectiveAgentPermissions(effective, categories, provider_preference)


DEFAULT_AGENT_DEFINITIONS = (
    AgentDefinition(
        agent_id="orbit.generalist",
        display_name="ORBIT Generalist",
        description="Plans and executes bounded owner-requested tasks using ORBIT's existing tools.",
        role="generalist",
        capabilities=frozenset({"task.plan", *(f"tool.category.{category}" for category in KNOWN_TOOL_CATEGORIES)}),
        allowed_tool_categories=KNOWN_TOOL_CATEGORIES,
        provider_preference="auto",
        preferred_model=None,
    ),
)


class AgentRegistry:
    """Controlled, code-defined versioned registry. It has no runtime mutation API."""

    def __init__(self, definitions: tuple[AgentDefinition, ...] = DEFAULT_AGENT_DEFINITIONS) -> None:
        if not definitions:
            raise ValueError("Agent registry cannot be empty.")
        versions: set[tuple[str, int]] = set()
        for definition in definitions:
            key = (definition.agent_id, definition.version)
            if key in versions:
                raise ValueError("Agent registry contains a duplicate ID/version.")
            versions.add(key)
        self._definitions = tuple(definitions)

    def resolve(self, agent_id: str, version: int | None = None) -> AgentDefinition:
        matches = [item for item in self._definitions if item.agent_id == agent_id]
        if version is not None:
            matches = [item for item in matches if item.version == version]
        elif matches:
            latest = max(item.version for item in matches)
            matches = [item for item in matches if item.version == latest]
        if not matches:
            raise LookupError("Agent definition or registry version is unavailable.")
        definition = matches[0]
        if not definition.enabled:
            raise PermissionError("Agent definition is disabled.")
        return definition

    def list_enabled(self) -> tuple[AgentDefinition, ...]:
        latest_by_id: dict[str, AgentDefinition] = {}
        for item in self._definitions:
            prior = latest_by_id.get(item.agent_id)
            if prior is None or item.version > prior.version:
                latest_by_id[item.agent_id] = item
        return tuple(sorted((item for item in latest_by_id.values() if item.enabled), key=lambda item: item.agent_id))


_DEFAULT_REGISTRY = AgentRegistry()


def get_agent_registry() -> AgentRegistry:
    return _DEFAULT_REGISTRY
