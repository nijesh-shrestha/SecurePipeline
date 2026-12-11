"""SecurePipeline ADK sub-agents.

Each agent exposes a uniform ``run(...) -> <structured>`` interface so the
orchestrator can drive them without framework coupling. They are designed to
be wrapped by Google ADK ``LlmAgent``/``Agent`` objects in ``orchestrator.py``.
"""

from .performance_analyst import PerformanceAnalystAgent
from .security_auditor import SecurityAuditorAgent
from .test_generator import UnitTestGeneratorAgent

__all__ = [
    "PerformanceAnalystAgent",
    "SecurityAuditorAgent",
    "UnitTestGeneratorAgent",
]
