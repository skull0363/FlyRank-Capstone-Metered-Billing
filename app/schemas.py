from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_TOKENS_PER_REQUEST = 10_000_000
TokenCount = Annotated[int, Field(ge=0, le=MAX_TOKENS_PER_REQUEST)]


class TokenUsageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: TokenCount = 0
    cached_input_tokens: TokenCount = 0
    output_tokens: TokenCount = 0
    reasoning_tokens: TokenCount = 0

    @model_validator(mode="after")
    def check_categories(self):
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError("cached_input_tokens is part of input_tokens, so it cannot exceed it")
        if self.reasoning_tokens > self.output_tokens:
            raise ValueError("reasoning_tokens is part of output_tokens, so it cannot exceed it")
        if self.input_tokens + self.output_tokens == 0:
            raise ValueError("a token usage record must contain at least one token")
        return self


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tokens: TokenUsageIn | None = None  # omit for a plain API-call billable action
