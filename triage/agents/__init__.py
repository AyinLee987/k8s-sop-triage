"""Named policies for repeatable comparisons. The original three defaults are unchanged."""

from triage.agents.code_sop import CodeSopAgent
from triage.agents.rule_baseline import RuleBaselineAgent
from triage.agents.text_sop import TextSopAgent


class StartupRecoveryAgent(CodeSopAgent):
    name = "code-startup"

    def __init__(self, llm=None, sop_extra=None):
        super().__init__(llm, sop_extra, recover_startup=True)


class RedisReviewAgent(CodeSopAgent):
    name = "code-redis-review"

    def __init__(self, llm=None, sop_extra=None):
        super().__init__(llm, sop_extra, review_redis_auth=True)


class RedisReadAgent(CodeSopAgent):
    name = "code-redis-read"

    def __init__(self, llm=None, sop_extra=None):
        super().__init__(llm, sop_extra, read_redis_peer=True)


class ApiServiceAgent(CodeSopAgent):
    name = "code-api-service"

    def __init__(self, llm=None, sop_extra=None):
        super().__init__(llm, sop_extra, recover_api_service=True)


ARMS = {
    cls.name: cls
    for cls in (
        RuleBaselineAgent,
        TextSopAgent,
        CodeSopAgent,
        StartupRecoveryAgent,
        RedisReviewAgent,
        RedisReadAgent,
        ApiServiceAgent,
    )
}
ARM_HELP = "Comma-separated choices: " + ", ".join(ARMS) + ". Review policies are opt-in."

__all__ = ["ARMS", "ARM_HELP", "CodeSopAgent", "RuleBaselineAgent", "TextSopAgent"]
