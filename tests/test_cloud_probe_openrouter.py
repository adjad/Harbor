"""Connect's model probe: OpenRouter's public model list never stands in for a key test."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from service import main
from service.inference.omlx_client import SanitizedHTTPStatusError


def status_error(status):
    """What the inference client raises for a provider's non-2xx answer."""
    import httpx
    request = httpx.Request("POST", "https://inference.invalid/request")
    return SanitizedHTTPStatusError(f"Remote inference returned HTTP {status}", request=request,
                                    response=httpx.Response(status, request=request))


class Probe:
    def __init__(self, provider, answer=True):
        self.provider = SimpleNamespace(name=provider)
        self.answer = answer
        self.chats = 0

    async def chat(self, model, messages, max_tokens=16):
        self.chats += 1
        if self.answer is False:
            raise status_error(401)
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"choices": [{"message": {"content": "OK"}}]}


def run(probe, listed):
    return asyncio.run(main._cloud_model_answers(probe, "anthropic/claude-haiku-5.5", listed))


def test_openrouter_listed_model_still_sends_one_completion():
    probe = Probe("openrouter")
    assert run(probe, ["anthropic/claude-haiku-5.5"]) is True
    assert probe.chats == 1


def test_openrouter_bad_key_fails_even_when_the_model_is_listed():
    probe = Probe("openrouter", answer=False)
    with pytest.raises(HTTPException) as caught:
        run(probe, ["anthropic/claude-haiku-5.5"])
    # The key is what failed, so Connect must not send the person to the model ID.
    assert caught.value.detail == "The provider rejected that key."


@pytest.mark.parametrize("status", [400, 404])
def test_a_model_the_provider_does_not_serve_is_still_a_model_id_problem(status):
    assert run(Probe("openrouter", answer=status_error(status)), []) is False


@pytest.mark.parametrize("failure", [status_error(402), status_error(429), OSError("synthetic offline")])
def test_no_credits_a_rate_limit_or_no_network_is_not_blamed_on_the_model(failure):
    with pytest.raises(HTTPException) as caught:
        run(Probe("openrouter", answer=failure), ["anthropic/claude-haiku-5.5"])
    assert caught.value.detail == "The provider could not be reached or rejected the credential."


def test_other_providers_keep_the_listing_shortcut():
    probe = Probe("openai-compatible")
    assert run(probe, ["anthropic/claude-haiku-5.5"]) is True
    assert probe.chats == 0


def test_openrouter_s_404_under_the_no_retention_request_is_named_at_connect():
    """The client marks OpenRouter's completion 404 (no provider meets the data policy, or no such
    model); Connect says so in the shared words instead of blaming the model ID alone."""
    import httpx
    from service.inference.omlx_client import NoPrivateProviderError
    from service.inference.remote_policy import OPENROUTER_NO_PRIVATE_PROVIDER
    request = httpx.Request("POST", "https://inference.invalid/request")
    failure = NoPrivateProviderError("Remote inference returned HTTP 404", request=request,
                                     response=httpx.Response(404, request=request))
    with pytest.raises(HTTPException) as caught:
        run(Probe("openrouter", answer=failure), ["anthropic/claude-haiku-5.5"])
    assert caught.value.status_code == 400 and caught.value.detail == OPENROUTER_NO_PRIVATE_PROVIDER
