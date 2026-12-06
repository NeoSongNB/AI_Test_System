"""Emit one online trace and one evaluation trace from ordinary Python functions."""

import asyncio
import os

from project_b_agent_sdk import Client, RUN_HEADER, TRACE_HEADER, TRIAL_HEADER


async def main():
    with Client(
        os.environ.get("PROJECT_B_TRACE_ENDPOINT", "http://127.0.0.1:8790"),
        os.environ["PROJECT_B_TRACE_API_KEY"],
        agent_id="example-agent",
        agent_version="1.0",
        capture_output=True,
    ) as client:

        @client.trace("lookup", "retrieval")
        async def lookup(label):
            await asyncio.sleep(0)
            client.set_span_metadata({"source": "local-demo"})
            return {"label": label}

        @client.trace("answer", "agent")
        async def answer(labels):
            return await asyncio.gather(*(lookup(label) for label in labels))

        print("Online result:", await answer(["first", "second"]))
        headers = {RUN_HEADER: "demo-run", TRIAL_HEADER: "demo-trial", TRACE_HEADER: "demo-trace"}
        with client.trace_context_from_headers(headers, metadata={"suite": "sdk-demo"}):
            print("Evaluation result:", await answer(["third", "fourth"]))
        print("Finished waiting:", await asyncio.to_thread(client.flush))
        print("Export:", client.stats)


if __name__ == "__main__":
    asyncio.run(main())
