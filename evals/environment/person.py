"""Answer one of the department's questions as the person, on a Claude plan (-T plan=true).

    python person.py MODEL SYSTEM_PROMPT QUESTION

Without a plan, Inspect's `person` model role answers instead (evals/department.py).
"""

import sys

import anyio
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query


async def main(model: str, system_prompt: str, question: str) -> None:
    options = ClaudeAgentOptions(model=model, system_prompt=system_prompt, tools=[], setting_sources=[], cwd="/tmp")
    answer = None
    async for message in query(prompt=question, options=options):
        if isinstance(message, ResultMessage):
            answer = message
    if answer is None or answer.is_error:
        sys.exit(f"the person could not answer: {answer.result if answer else 'no result'}")
    print(answer.result)


if __name__ == "__main__":
    anyio.run(main, *sys.argv[1:])
