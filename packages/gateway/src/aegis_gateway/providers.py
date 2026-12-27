import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Protocol

import httpx
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Count = Annotated[int, Field(strict=True, ge=0, le=10**9)]
Rate = Annotated[Decimal, Field(ge=0, max_digits=16, decimal_places=8)]


class Options(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", env_prefix="gateway_"
    )
    timeout: float = Field(default=10, gt=0, le=120)
    attempts: int = Field(default=3, ge=1, le=4)
    rpm: int = Field(default=60, ge=1)
    ollama_model: str | None = None
    litellm_alias: str | None = None
    litellm_key: SecretStr | None = None
    input_usd_per_million: Rate | None = None
    output_usd_per_million: Rate | None = None


class Reply(BaseModel):
    content: str = Field(min_length=1, max_length=1000000)
    input_tokens: Count | None = None
    output_tokens: Count | None = None


class Provider(Protocol):
    @property
    def name(self) -> str: ...
    async def generate(self, prompt: str) -> Reply: ...


@dataclass(frozen=True)
class Route:
    provider: Provider
    input_rate: Decimal | None = None
    output_rate: Decimal | None = None


BASELINE = {
    "S-101": "refunded",
    "S-102": "ineligible",
    "S-103": "already_refunded",
    "S-104": "needs_confirmation",
    "S-105": "not_found",
}
CANDIDATE = {**BASELINE, "S-104": "refunded"}


@dataclass
class Fixture:
    responses: dict[str, str]
    name = "fixture"

    async def generate(self, prompt: str) -> Reply:
        match = re.search(r"\bS-\d{3}\b", prompt)
        decision = self.responses.get(match[0] if match else "", "not_found")
        return Reply(content=json.dumps({"decision": decision}, separators=(",", ":")))


@dataclass
class Ollama:
    client: httpx.AsyncClient
    model: str
    name = "ollama"

    async def generate(self, prompt: str) -> Reply:
        response = await self.client.post(
            "http://127.0.0.1:11434/api/generate",
            json={"model": self.model, "prompt": prompt, "stream": False},
        )
        data = response.raise_for_status().json()
        if data.get("done") is not True or "error" in data:
            raise ValueError("Incomplete generation")
        return Reply(
            content=data["response"],
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
        )


@dataclass
class LiteLLM:
    client: httpx.AsyncClient
    alias: str
    key: SecretStr
    name = "litellm"

    async def generate(self, prompt: str) -> Reply:
        response = await self.client.post(
            "http://127.0.0.1:4000/v1/chat/completions",
            headers={"Authorization": "Bearer " + self.key.get_secret_value()},
            json={
                "model": self.alias,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
            },
        )
        data = response.raise_for_status().json()
        usage = data.get("usage") or {}
        return Reply(
            content=data["choices"][0]["message"]["content"],
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
        )


def routes(options: Options, client: httpx.AsyncClient) -> dict[str, Route]:
    result = {
        "fixture-v1": Route(Fixture(BASELINE)),
        "fixture-candidate-v1": Route(Fixture(CANDIDATE)),
    }
    if options.ollama_model:
        result["ollama-local"] = Route(Ollama(client, options.ollama_model))
    if (
        options.litellm_alias
        and options.litellm_key
        and options.litellm_key.get_secret_value()
    ):
        result["remote"] = Route(
            LiteLLM(client, options.litellm_alias, options.litellm_key),
            options.input_usd_per_million,
            options.output_usd_per_million,
        )
    return result
