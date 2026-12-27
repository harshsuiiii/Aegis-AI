"""Exercise every frozen scenario with deterministic offline scripts."""

import asyncio

from .graph import Agent
from .service import Simulation, simulate
from .simulator import scenarios


async def main() -> None:
    ids = list(scenarios())
    agents: list[Agent] = ["baseline", "reverse", "candidate", "duplicate"]
    for agent in agents:
        report = await simulate(
            Simulation(
                case_ids=ids[::-1] if agent == "reverse" else ids,
                agent=agent,
                repetitions=2,
                k=2,
            )
        )
        failed = [
            row.case_id for row in report.attempts[0].results if row.verdict == "fail"
        ]
        print(
            f"{agent}  passes={[batch.passes for batch in report.attempts]}/50  pass@2={report.pass_at_k:.2f}  pass^2={report.pass_all_k:.2f}  failed={failed}"
        )


if __name__ == "__main__":
    asyncio.run(main())
