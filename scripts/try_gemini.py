import asyncio
import os
from time import perf_counter

from fastapi import FastAPI
from google.auth import default as default_credentials
from google.genai import errors as genai_errors

from integrations.gemini.api import (
    DEFAULT_GEMINI_FALLBACK_MODEL,
    DEFAULT_GEMINI_MODEL,
    GEMINI_TIMEOUT_SECONDS,
    start_gemini,
    stop_gemini,
)


async def main():
    models = {
        "1": DEFAULT_GEMINI_MODEL,
        "2": DEFAULT_GEMINI_FALLBACK_MODEL,
        "3": "gemini-3.8-flash",
        "4": "gemini-4-hydrogen",
    }
    for number, model in models.items():
        print(f"{number}. {model}")
    choices = input(
        "Choose model number(s), separated by spaces (or q to quit): "
    ).strip().lower()
    if choices == "q":
        return
    selected = choices.split()
    if not selected or any(choice not in models for choice in selected):
        raise ValueError("Choose one or more of 1, 2, 3, 4, or q")

    prompt = input("Prompt [Reply with exactly OK.]: ").strip()
    if not prompt:
        prompt = "Reply with exactly OK."

    if not os.getenv("GOOGLE_CLOUD_PROJECT", "").strip() and not os.getenv(
        "GEMINI_API_KEY", ""
    ).strip():
        _, project = default_credentials()
        if not project:
            raise RuntimeError(
                "No Google Cloud project detected; set GOOGLE_CLOUD_PROJECT "
                "or GEMINI_API_KEY"
            )
        os.environ["GOOGLE_CLOUD_PROJECT"] = project
        print(f"Using Google Cloud project: {project}")

    app = FastAPI()
    await start_gemini(app)
    try:
        client = app.state.gemini_client
        if client is None:
            raise RuntimeError("Set GOOGLE_CLOUD_PROJECT or GEMINI_API_KEY first")
        for choice in selected:
            model = models[choice]
            start = perf_counter()
            try:
                async with asyncio.timeout(GEMINI_TIMEOUT_SECONDS):
                    response = await client.models.generate_content(
                        model=model,
                        contents=prompt,
                    )
            except TimeoutError:
                print(f"\n{model} timed out after {GEMINI_TIMEOUT_SECONDS} seconds")
                continue
            except genai_errors.APIError as exc:
                print(f"\n{model} failed with status {exc.code}: {exc.message}")
                continue

            elapsed = perf_counter() - start
            if not response.text or not response.text.strip():
                print(f"\n{model} returned no text")
                continue
            print(f"\n{model}:\n{response.text.strip()}")
            print(f"Response time: {elapsed:.2f} seconds")
    finally:
        await stop_gemini(app)


if __name__ == "__main__":
    asyncio.run(main())
