"""Explainable, no-lookahead Career policy and agent-team declarations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .models import CareerAction, EnergyAllocation


@dataclass(frozen=True)
class AgentRole:
    agent_id: str
    responsibility: str
    tools: tuple[str, ...]


AGENT_TEAM = (
    AgentRole("career_sim.career_strategist", "Long-horizon strategy and plan revision", ("career_sim.observe",)),
    AgentRole("career_sim.event_inbox_analyst", "Current-event analysis without future access", ("career_sim.observe",)),
    AgentRole("career_sim.risk_officer", "Observed-state risk checks", ("career_sim.observe",)),
    AgentRole("career_sim.resource_allocator", "Quarterly energy allocation", ("career_sim.observe",)),
    AgentRole("career_sim.relationship_planner", "Relationship strategy", ("career_sim.observe",)),
    AgentRole("career_sim.performance_reviewer", "Six-month evidence review", ("career_sim.score",)),
    AgentRole("career_sim.memory_curator", "Candidate-only memory proposals", ("career_sim.memory_candidate",)),
)


class ExplainableCareerPolicy:
    version = "career-policy/v1"

    def decide(self, observation: Mapping[str, Any]) -> CareerAction:
        if observation.get("future_fields_omitted") is not True:
            raise ValueError("policy refuses observations without future-isolation proof")
        health = observation["health"]
        wealth = observation["wealth"]
        relationships = observation["relationships"]
        skills = observation["skills"]
        event = observation.get("current_event") or {}
        reasons = []
        if health["energy"] < 38 or health["stress"] > 65 or event.get("kind") == "health":
            action_id = "recover_health"
            allocation = EnergyAllocation(20, 15, 15, 50)
            reasons.append("observed health constraint")
        elif wealth["cash"] < 40:
            action_id = "save_wealth"
            allocation = EnergyAllocation(25, 15, 20, 40)
            reasons.append("observed liquidity constraint")
        elif relationships["manager"] < 40 or event.get("kind") == "relationship":
            action_id = "build_relationships"
            allocation = EnergyAllocation(25, 15, 45, 15)
            reasons.append("observed relationship constraint")
        elif skills["technical"] < 60 or event.get("kind") == "learning":
            action_id = "train_skill"
            allocation = EnergyAllocation(25, 45, 15, 15)
            reasons.append("observed capability opportunity")
        else:
            action_id = "focus_performance"
            allocation = EnergyAllocation(45, 20, 20, 15)
            reasons.append("balanced performance progression")
        return CareerAction(
            action_id=action_id,
            allocation=allocation,
            reason="; ".join(reasons) + f" at month {observation['observed_through_month']}",
            expected_state_hash=str(observation["state_hash"]),
            policy_version=self.version,
        )


def create_policy() -> ExplainableCareerPolicy:
    return ExplainableCareerPolicy()


def register_agent_team() -> tuple[AgentRole, ...]:
    return AGENT_TEAM


def register_skills() -> tuple[dict[str, str], ...]:
    return (
        {"id": "career_sim.skill.long_horizon_plan", "version": "1.0.0"},
        {"id": "career_sim.skill.current_event_analysis", "version": "1.0.0"},
        {"id": "career_sim.skill.risk_check", "version": "1.0.0"},
        {"id": "career_sim.skill.energy_allocation", "version": "1.0.0"},
        {"id": "career_sim.skill.performance_review", "version": "1.0.0"},
    )
