from agent_core.contracts.person import Question
from agent_core.contracts.registry import register


@register("person", "printer")
class Printer:
    """No one is there to answer, as with `nobody`; what the run tells is printed. `agent-core job` gives it a run with no
    person at the terminal, so that a node's shown outputs are printed (SHOW-2)."""

    async def tell(self, text: str) -> None:
        print(text, flush=True)

    async def ask(self, question: Question) -> str | None:
        return None

    async def hear(self) -> str | None:
        return None
