from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.registry import (
    KNOWN_CAPABILITIES,
    AgentDefinition,
    AgentProviderPreference,
    AgentRegistry,
    EffectiveAgentPermissions,
    PrivacyCeiling,
    definition_fingerprint,
    intersect_agent_permissions,
)
from app.models.entities import AgentDefinitionVersion


TaskType = Literal["auto", "general", "coding", "research", "desktop"]
FALLBACK_AGENT_ID = "orbit.generalist"

_TASK_REQUIREMENTS: dict[str, frozenset[str]] = {
    "general": frozenset({"task.plan"}),
    "coding": frozenset({"task.plan", "tool.category.developer"}),
    "research": frozenset({"task.plan", "tool.category.files"}),
    "desktop": frozenset({"task.plan", "tool.category.desktop"}),
}
_TASK_KEYWORDS: dict[str, frozenset[str]] = {
    "coding": frozenset({"code", "coding", "debug", "refactor", "program", "programming", "compile", "typescript", "python"}),
    "research": frozenset({"research", "analyze", "analyse", "compare", "summarize", "summarise", "investigate", "explain", "report"}),
    "desktop": frozenset({"desktop", "window", "screenshot", "launch", "click", "notepad", "mouse", "keyboard"}),
}
_CAPABILITY_SPECIALIZATIONS: dict[str, str] = {
    "tool.category.developer": "coding",
    "tool.category.files": "research",
    "tool.category.desktop": "desktop",
}


class AgentRoutingError(PermissionError):
    """No registered agent safely satisfies a task's routing requirements."""


@dataclass(frozen=True, slots=True)
class AgentRoutingDecision:
    task_type: str
    definition: AgentDefinition
    fingerprint: str
    permissions: EffectiveAgentPermissions
    explanation: str
    rejection_reasons: tuple[str, ...]


def classify_task_type(objective: str) -> tuple[str, tuple[str, ...]]:
    """Classify only unambiguous keyword matches; ambiguous text stays general."""
    if not isinstance(objective, str) or not objective.strip():
        raise AgentRoutingError("Task objective is empty; routing cannot be determined.")
    words = set(re.findall(r"[a-z0-9]+", objective.casefold()))
    matches = tuple(sorted(
        task_type for task_type, keywords in _TASK_KEYWORDS.items()
        if words.intersection(keywords)
    ))
    if len(matches) == 1:
        return matches[0], matches
    return "general", matches


def _candidate_permissions(
    db: Session,
    definition: AgentDefinition,
    *,
    privacy_ceiling: PrivacyCeiling,
    required_capabilities: frozenset[str],
    parent_capabilities: frozenset[str],
    parent_provider_preference: AgentProviderPreference,
) -> tuple[EffectiveAgentPermissions | None, str | None]:
    if not definition.enabled:
        return None, "latest registered definition is disabled"
    fingerprint = definition_fingerprint(definition)
    pinned = db.scalar(select(AgentDefinitionVersion).where(
        AgentDefinitionVersion.agent_id == definition.agent_id,
        AgentDefinitionVersion.version == definition.version,
    ))
    if pinned is not None and pinned.fingerprint != fingerprint:
        return None, "registered definition conflicts with its immutable pinned fingerprint"
    try:
        permissions = intersect_agent_permissions(
            parent_capabilities,
            parent_provider_preference,
            definition,
            parent_privacy_ceiling=privacy_ceiling,
        )
    except PermissionError as exc:
        return None, str(exc)
    if "task.plan" not in permissions.capabilities:
        return None, "agent does not have the task.plan capability"
    missing = sorted(required_capabilities - permissions.capabilities)
    if missing:
        return None, f"missing required capabilities: {', '.join(missing)}"
    if privacy_ceiling == "local_only" and permissions.privacy_ceiling != "local_only":
        return None, "effective privacy allowance exceeds the requested local-only ceiling"
    if permissions.provider_preference == "cloud" and permissions.privacy_ceiling == "local_only":
        return None, "cloud-only provider preference is incompatible with local-only privacy"
    return permissions, None


def route_agent(
    db: Session,
    registry: AgentRegistry,
    *,
    objective: str,
    requested_agent_id: str | None = None,
    task_type: TaskType = "auto",
    required_capabilities: tuple[str, ...] = (),
    privacy_ceiling: PrivacyCeiling = "local_only",
    parent_capabilities: frozenset[str] = KNOWN_CAPABILITIES,
    parent_provider_preference: AgentProviderPreference = "auto",
) -> AgentRoutingDecision:
    """Select a pinned, available agent without widening capabilities or privacy.

    Availability is limited to the current enabled registry definition and its
    immutable fingerprint. Provider health is intentionally not probed here;
    the existing provider router handles local failures under the same ceiling.
    """
    if privacy_ceiling not in {"local_only", "cloud_allowed"}:
        raise AgentRoutingError("Privacy ceiling is missing or unsupported.")
    if task_type not in {"auto", "general", "coding", "research", "desktop"}:
        raise AgentRoutingError("Task type is unsupported.")
    if not isinstance(parent_capabilities, frozenset) or not parent_capabilities <= KNOWN_CAPABILITIES:
        raise AgentRoutingError("Parent capability ceiling is missing or invalid.")
    if parent_provider_preference not in {"local", "auto", "cloud"}:
        raise AgentRoutingError("Parent provider ceiling is missing or invalid.")
    if len(required_capabilities) > 12 or any(
        not isinstance(item, str) or item not in KNOWN_CAPABILITIES
        for item in required_capabilities
    ):
        raise AgentRoutingError("Required capability set is invalid or contains an unknown capability.")

    if task_type == "auto":
        resolved_type, inferred_matches = classify_task_type(objective)
    else:
        resolved_type, inferred_matches = task_type, ()
    requirements = _TASK_REQUIREMENTS[resolved_type] | frozenset(required_capabilities)
    current = registry.list_current()
    by_id = {item.agent_id: item for item in current}

    rejections: list[str] = []
    eligible: list[tuple[AgentDefinition, EffectiveAgentPermissions]] = []
    definitions = current
    if requested_agent_id is not None:
        definition = by_id.get(requested_agent_id)
        definitions = (definition,) if definition is not None else ()
        if definition is None:
            raise AgentRoutingError(f"Requested agent '{requested_agent_id}' is not registered; no fallback was selected.")

    for definition in definitions:
        permissions, reason = _candidate_permissions(
            db,
            definition,
            privacy_ceiling=privacy_ceiling,
            required_capabilities=requirements,
            parent_capabilities=parent_capabilities,
            parent_provider_preference=parent_provider_preference,
        )
        if reason is not None or permissions is None:
            rejections.append(f"{definition.agent_id} v{definition.version}: {reason or 'unavailable'}")
            continue
        eligible.append((definition, permissions))

    if requested_agent_id is not None:
        if not eligible:
            details = "; ".join(rejections) or "requested agent is unavailable"
            raise AgentRoutingError(f"Requested agent does not satisfy routing requirements: {details}.")
        selected, permissions = eligible[0]
        explanation = (
            f"Explicitly selected {selected.agent_id} v{selected.version}; required capabilities were checked, "
            f"effective privacy is {permissions.privacy_ceiling}."
        )
    else:
        matching_specializations = {resolved_type} if resolved_type != "general" else set()
        matching_specializations.update(
            specialization for capability, specialization in _CAPABILITY_SPECIALIZATIONS.items()
            if capability in requirements
        )
        specialized = [
            pair for pair in eligible
            if pair[0].task_specializations.intersection(matching_specializations)
        ]
        if specialized:
            selected, permissions = min(
                specialized,
                key=lambda pair: (
                    len(pair[0].allowed_tool_categories),
                    pair[0].agent_id,
                    -pair[0].version,
                ),
            )
            explanation = (
                f"Selected {selected.agent_id} v{selected.version} for {resolved_type}; specialization and "
                f"required capabilities match, effective privacy is {permissions.privacy_ceiling}."
            )
        else:
            fallback = next((pair for pair in eligible if pair[0].agent_id == FALLBACK_AGENT_ID), None)
            if fallback is None:
                details = "; ".join(rejections) or "no eligible specialization or safe fallback is registered"
                raise AgentRoutingError(f"No agent safely satisfies {resolved_type} routing requirements: {details}.")
            selected, permissions = fallback
            if inferred_matches:
                explanation = (
                    f"Objective matched multiple specializations ({', '.join(inferred_matches)}); selected the "
                    f"verified general fallback {selected.agent_id} v{selected.version}. "
                    f"Required capabilities match and effective privacy is {permissions.privacy_ceiling}."
                )
            else:
                explanation = (
                    f"No eligible specialization matched {resolved_type}; selected the verified general fallback "
                    f"{selected.agent_id} v{selected.version}. Required capabilities match and effective privacy is "
                    f"{permissions.privacy_ceiling}."
                )

    return AgentRoutingDecision(
        task_type=resolved_type,
        definition=selected,
        fingerprint=definition_fingerprint(selected),
        permissions=permissions,
        explanation=explanation,
        rejection_reasons=tuple(rejections),
    )
