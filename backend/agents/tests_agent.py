from backend.agents.base_agent import BaseAgent


class TestsAgent(BaseAgent):
    __test__ = False  # not a pytest test class despite the name
    agent_type = "tests"
