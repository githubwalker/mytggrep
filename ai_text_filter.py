"""AI-based text filter: asks a chat model a yes/no question about the text."""

import sys
from typing import Callable
from urllib.parse import urlsplit

from openai import AzureOpenAI, BadRequestError, OpenAI
from openai.types.chat import ChatCompletionMessageParam

TextPredicate = Callable[[str], bool]

# Appended to the AI_FILTER prompt so the answer is easy to parse. Only the last word counts,
# so AI_FILTER may ask for a short trace first (e.g. "куплю 100 евро -> GET + EUR -> no"):
# it lets a model with thinking off get hard cases right for a few output tokens.
# Thinking is set per model with AI_EXTRA_PARAMS (see make_ai_filter).
ANSWER_FORMAT = "The last word of your answer must be yes or no."

# Request fields the filter always sets itself; AI_EXTRA_PARAMS must not contain them
RESERVED_PARAMS = frozenset({"model", "messages"})


def make_ai_client(endpoint: str, api_key: str, api_version: str) -> OpenAI:
    """Client for the Azure endpoint; ``api_version`` "v1" selects the version-less v1 API.

    v1 has no api-version query parameter and works for Azure OpenAI and for Foundry
    models (Kimi, DeepSeek, Llama...). Only scheme + host of ``endpoint`` are used then,
    so a Foundry project URL (.../api/projects/<name>) is fine too.
    Any other ``api_version`` (e.g. "2024-12-01-preview") goes through ``AzureOpenAI``.
    """
    if api_version.casefold() == "v1":
        url = urlsplit(endpoint)
        return OpenAI(base_url=f"{url.scheme}://{url.netloc}/openai/v1/", api_key=api_key, timeout=60)
    return AzureOpenAI(api_version=api_version, azure_endpoint=endpoint, api_key=api_key, timeout=60)


def is_yes(answer: str | None) -> bool:
    """True if the last word of the answer is "yes" ("yes", " YES. ", "GET + RUB -> yes"...); False otherwise."""
    words = (answer or "").split()
    if not words:
        return False
    return words[-1].strip(".!\"'*`").casefold() == "yes"


def make_ai_filter(
    client: OpenAI, model: str, prompt: str, extra_params: dict[str, object] | None = None
) -> TextPredicate:
    """Return ``text -> bool`` that is True only if the model answers "yes".

    Any API error (network, timeout, rate limit, content filter...) counts as "no".
    ``client`` may be ``OpenAI`` or ``AzureOpenAI``; for Azure ``model`` is the deployment name.
    ``extra_params`` are added to the top level of the request body as they are, e.g. thinking
    settings, which every provider names differently: {"reasoning_effort": "none"},
    {"thinking": {"type": "disabled"}}... They may override max_completion_tokens.
    """
    extra_params = dict(extra_params or {})
    reserved = RESERVED_PARAMS & extra_params.keys()
    if reserved:
        raise ValueError(f"extra_params must not contain {', '.join(sorted(reserved))}: the filter sets them itself")
    system_prompt = f"{prompt.strip()}\n\n{ANSWER_FORMAT}"

    def ai_filter(text: str) -> bool:
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text},
        ]
        try:
            response = client.chat.completions.create(
                messages=messages,
                max_completion_tokens=16384,
                model=model,
                # extra_body accepts any field, also ones the SDK doesn't know (thinking, output_config...)
                extra_body=extra_params or None,
            )
            answer = response.choices[0].message.content
        except BadRequestError as e:
            hint = " (check that the model accepts the AI_EXTRA_PARAMS fields)" if extra_params else ""
            print(f"AI filter request rejected, treating as 'no'{hint}: {e}", file=sys.stderr)
            return False
        except Exception as e:
            print(f"AI filter request failed, treating as 'no': {type(e).__name__}: {e}", file=sys.stderr)
            return False
        return is_yes(answer)

    return ai_filter
