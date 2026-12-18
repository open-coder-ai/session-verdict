"""V-D6: a verdict that rests on a session reader nobody has witnessed is capped at Can't tell.

A reader is Witnessed only when its format was seen in a live run of that agent (data/agents.json); every reader but
Claude Code's is not, and what each rests on is its evidence tier (data/agent_tiers.json, the README's table). The
events such a reader gives stay on the page, but a Done or a Partly done built on them would be a claim about a format
nobody has seen, so the verdict stops at Can't tell. Not done is kept: a cap only lowers a verdict, and Not done is
already lower than Can't tell. The report names the agent and its tier, on the could-not-see line and in the reason.
"""
from __future__ import annotations

import dataclasses

from ..readers import agent_info, agent_tier
from ..verdict import Decision, Verdict


def is_unwitnessed(agent: str) -> bool:
    """Whether the reader is neither witnessed nor owner-sampled. Owner-sampled is a recorded tier in data/agents.json
    that names its evidence: real owner-run sessions that record the agent's own exit codes (owner decision 2026-12-18).
    It lifts the cap; an agent with no such entry stays capped."""
    info = agent_info(agent)
    return not info["witnessed"] and not info.get("owner_sampled")


def capped(decision: Decision, agent: str) -> Decision:
    """The decision with V-D6 applied for an agent's reader that is not witnessed: at most Can't tell, Not done kept."""
    tier = agent_tier(agent)
    seen = (f"The {agent} session reader is not witnessed (evidence tier: {tier}): its format has not been seen in a "
            f"live {agent} run, so what it read is shown but the verdict goes no higher than Can't tell. Affects: "
            f"every claim. Next: read the events in record.json yourself, or check a session of a witnessed agent.")
    lines = (seen, *decision.could_not_see)
    if decision.verdict in (Verdict.NOT_DONE, Verdict.CANT_TELL):
        # already no higher than the cap, so its own reason stays
        return dataclasses.replace(decision, could_not_see=lines)
    why = f"the {agent} reader is not witnessed ({tier}), so nothing more than Can't tell can rest on what it read"
    return Decision(Verdict.CANT_TELL, why, decision.attention, lines, decision.gaps)
