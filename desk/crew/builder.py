import os
from crewai import Crew, Process
from crewai.llm import LLM

from desk.crew.agents import (
    scout_agent,
    researcher_agent,
    pm_agent,
    executioner_agent,
    risk_agent,
    shifter_agent,
    order_agent,
)
from desk.crew.tasks import (
    scout_task,
    research_task,
    pm_task,
    execution_task,
    monitor_task,
    shifter_task,
    order_agent_task,
)

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")

_deepseek_llm = None


def _get_llm():
    """Lazy LLM init — avoids import-time crash when API key is not set."""
    global _deepseek_llm
    if _deepseek_llm is None:
        _deepseek_llm = LLM(
            model="deepseek/deepseek-chat",
            base_url=DEEPSEEK_BASE,
            api_key=DEEPSEEK_API_KEY,
            temperature=0.3,
        )
    return _deepseek_llm


_desk_crew_cache = None


def build_trading_desk_crew() -> Crew:
    """Build the full multi-agent trading desk with all phases."""
    global _desk_crew_cache
    if _desk_crew_cache is None:
        _desk_crew_cache = Crew(
            agents=[
                scout_agent,
                researcher_agent,
                pm_agent,
                executioner_agent,
                risk_agent,
                shifter_agent,
                order_agent,  # Central order router (all phases)
            ],
            tasks=[
                scout_task,
                research_task,
                pm_task,
                execution_task,
                monitor_task,
                shifter_task,
                order_agent_task,  # Order routing task (runs continuously)
            ],
            process=Process.hierarchical,
            manager_llm=_get_llm(),
            verbose=True,
        )
    return _desk_crew_cache
