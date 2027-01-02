from __future__ import annotations

import re
import hashlib
import json
from dataclasses import dataclass, replace
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models.entities import AgentDefinitionVersion


KNOWN_TOOL_CATEGORIES = frozenset({"system", "desktop", "files", "developer", "utility"})
KNOWN_CAPABILITIES = frozenset({"task.plan", *(f"tool.category.{category}" for category in KNOWN_TOOL_CATEGORIES)})
KNOWN_TASK_SPECIALIZATIONS = frozenset({"coding", "research", "desktop"})
AgentProviderPreference = Literal["local", "auto", "cloud"]
PrivacyCeiling = Literal["local_only", "cloud_allowed"]


def _definition_payload(definition: AgentDefinition) -> dict[str, object]:
    """Canonical representation of every definition field that can affect behavior."""
    payload: dict[str, object] = {
        "fingerprint_schema": 1,
        "agent_id": definition.agent_id,
        "display_name": definition.display_name,
        "description": definition.description,
        "role": definition.role,
        "capabilities": sorted(definition.capabilities),
        "allowed_tool_categories": sorted(definition.allowed_tool_categories),
        "provider_preference": definition.provider_preference,
        "preferred_model": definition.preferred_model,
        "enabled": definition.enabled,
        "version": definition.version,
        "context_access": definition.context_access,
    }
    # Version 1 definitions predate delegation. Omitting the deny-by-default empty
    # policy preserves their historical fingerprint; any delegation-capable entry
    # must explicitly opt into schema 1 and is fingerprinted with its child allowlist.
    if definition.delegation_policy_version > 0:
        payload["delegation_policy_version"] = definition.delegation_policy_version
        payload["allowed_child_agent_ids"] = list(definition.allowed_child_agent_ids)
    # Empty metadata preserves fingerprints for existing definitions. Explicit
    # specializations are security-relevant routing metadata and are fingerprinted.
    if definition.task_specializations:
        payload["task_specializations"] = sorted(definition.task_specializations)
    if definition.memory_access != "none":
        payload["memory_access"] = definition.memory_access
    return payload


def definition_fingerprint(definition: AgentDefinition) -> str:
    canonical = json.dumps(_definition_payload(definition), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def pin_definition_version(db: Session, definition: AgentDefinition, *, commit: bool = True) -> str:
    """Persist an immutable ID/version fingerprint, rejecting changed contents."""
    fingerprint = definition_fingerprint(definition)
    definition_json = json.dumps(
        _definition_payload(definition), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    db.execute(
        sqlite_insert(AgentDefinitionVersion)
        .values(
            agent_id=definition.agent_id,
            version=definition.version,
            fingerprint=fingerprint,
            definition_json=definition_json,
        )
        .on_conflict_do_nothing(index_elements=["agent_id", "version"])
    )
    pinned = db.scalar(
        select(AgentDefinitionVersion).where(
            AgentDefinitionVersion.agent_id == definition.agent_id,
            AgentDefinitionVersion.version == definition.version,
        )
    )
    if commit:
        db.commit()
    if pinned is None or pinned.fingerprint != fingerprint or pinned.definition_json != definition_json:
        raise PermissionError(
            "Agent definition contents changed without an explicit registry version change."
        )
    return fingerprint


def intersect_privacy_ceilings(parent: PrivacyCeiling, child: PrivacyCeiling) -> PrivacyCeiling:
    if parent not in {"local_only", "cloud_allowed"} or child not in {"local_only", "cloud_allowed"}:
        raise PermissionError("Privacy ceiling is missing or invalid.")
    return "local_only" if "local_only" in {parent, child} else "cloud_allowed"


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
    memory_access: Literal["none", "owner_memory"] = "none"
    delegation_policy_version: int = 0
    allowed_child_agent_ids: tuple[str, ...] = ()
    task_specializations: frozenset[str] = frozenset()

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
        if not isinstance(self.task_specializations, frozenset):
            raise ValueError("Agent task specializations must be an immutable set.")
        if not self.task_specializations <= KNOWN_TASK_SPECIALIZATIONS:
            raise ValueError("Agent task specializations contain an unknown category.")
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
        if self.memory_access not in {"none", "owner_memory"}:
            raise ValueError("Agent persistent-memory access policy is unsupported.")
        if self.delegation_policy_version not in {0, 1}:
            raise ValueError("Agent delegation policy version is unsupported.")
        if not isinstance(self.allowed_child_agent_ids, tuple):
            raise ValueError("Allowed child agent IDs must be an immutable tuple.")
        if self.delegation_policy_version == 0 and self.allowed_child_agent_ids:
            raise ValueError("A child allowlist requires an explicit delegation policy version.")
        if self.delegation_policy_version == 1:
            if not self.allowed_child_agent_ids:
                raise ValueError("A delegation-capable agent must declare an explicit child allowlist.")
            if len(set(self.allowed_child_agent_ids)) != len(self.allowed_child_agent_ids):
                raise ValueError("Agent child allowlist contains duplicates.")
            if any(not re.fullmatch(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*", item) for item in self.allowed_child_agent_ids):
                raise ValueError("Allowed child agent IDs must be stable lowercase identifiers.")


@dataclass(frozen=True, slots=True)
class AgentExecutionContext:
    owner_id: str
    agent_id: str
    registry_version: int
    definition_fingerprint: str
    parent_execution_id: str | None
    task_id: str
    execution_id: str
    allowed_tool_categories: frozenset[str]
    provider_preference: AgentProviderPreference
    preferred_model: str | None
    privacy_ceiling: PrivacyCeiling
    context_access: Literal["none"] = "none"
    memory_access: Literal["none", "owner_memory"] = "none"


@dataclass(frozen=True, slots=True)
class EffectiveAgentPermissions:
    capabilities: frozenset[str]
    allowed_tool_categories: frozenset[str]
    provider_preference: AgentProviderPreference
    privacy_ceiling: PrivacyCeiling


def intersect_agent_permissions(
    parent_capabilities: frozenset[str],
    parent_provider_preference: AgentProviderPreference,
    child: AgentDefinition,
    parent_privacy_ceiling: PrivacyCeiling = "local_only",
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
    parent_ceiling = (
        "local_only"
        if parent_provider_preference == "local"
        else parent_privacy_ceiling
    )
    child_privacy: PrivacyCeiling = "local_only" if child.provider_preference == "local" else "cloud_allowed"
    return EffectiveAgentPermissions(
        effective,
        categories,
        provider_preference,
        intersect_privacy_ceilings(parent_ceiling, child_privacy),
    )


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
    AgentDefinition(
        agent_id="orbit.developer",
        display_name="ORBIT Developer",
        description="Plans bounded software development tasks with a restricted developer and file tool scope.",
        role="software_development",
        capabilities=frozenset({"task.plan", "tool.category.developer", "tool.category.files", "tool.category.utility"}),
        allowed_tool_categories=frozenset({"developer", "files", "utility"}),
        provider_preference="local",
        preferred_model=None,
        task_specializations=frozenset({"coding"}),
    ),
    AgentDefinition(
        agent_id="orbit.researcher",
        display_name="ORBIT Researcher",
        description="Plans bounded local research and synthesis tasks using file and utility tools.",
        role="research",
        capabilities=frozenset({"task.plan", "tool.category.files", "tool.category.utility"}),
        allowed_tool_categories=frozenset({"files", "utility"}),
        provider_preference="local",
        preferred_model=None,
        task_specializations=frozenset({"research"}),
    ),
    AgentDefinition(
        agent_id="orbit.desktop",
        display_name="ORBIT Desktop",
        description="Plans desktop tasks with desktop and utility tools; consequential operations retain approval gates.",
        role="desktop_automation",
        capabilities=frozenset({"task.plan", "tool.category.desktop", "tool.category.utility"}),
        allowed_tool_categories=frozenset({"desktop", "utility"}),
        provider_preference="local",
        preferred_model=None,
        task_specializations=frozenset({"desktop"}),
    ),
    AgentDefinition(
        agent_id="orbit.coordinator",
        display_name="ORBIT Coordinator",
        description="Coordinates an owner-approved bounded plan with explicitly allowlisted specialist agents.",
        role="task_coordinator",
        capabilities=frozenset({"task.plan", *(f"tool.category.{category}" for category in KNOWN_TOOL_CATEGORIES)}),
        allowed_tool_categories=KNOWN_TOOL_CATEGORIES,
        provider_preference="local",
        preferred_model=None,
        delegation_policy_version=1,
        allowed_child_agent_ids=("orbit.developer", "orbit.researcher", "orbit.desktop"),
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
        enabled = (item for item in latest_by_id.values() if item.enabled)
        # Keep the established generalist first for clients that display this
        # registry as the primary/default agent followed by available specialists.
        return tuple(sorted(enabled, key=lambda item: (item.agent_id != "orbit.generalist", item.agent_id)))

    def list_current(self) -> tuple[AgentDefinition, ...]:
        """Return the latest definition for every ID, including disabled entries."""
        latest_by_id: dict[str, AgentDefinition] = {}
        for item in self._definitions:
            prior = latest_by_id.get(item.agent_id)
            if prior is None or item.version > prior.version:
                latest_by_id[item.agent_id] = item
        return tuple(sorted(latest_by_id.values(), key=lambda item: item.agent_id))


_MEMORY_ENABLED_AGENT_DEFINITIONS = tuple(
    replace(definition, version=2, memory_access="owner_memory")
    for definition in DEFAULT_AGENT_DEFINITIONS
)

_DEFAULT_REGISTRY = AgentRegistry((*DEFAULT_AGENT_DEFINITIONS, *_MEMORY_ENABLED_AGENT_DEFINITIONS))


def get_agent_registry() -> AgentRegistry:
    return _DEFAULT_REGISTRY
