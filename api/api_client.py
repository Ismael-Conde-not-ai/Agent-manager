from collections import deque

from google import genai  # noqa: I001
from google.genai import errors as genai_errors
from google.genai import types
import httpx
import logging
import ollama
import os
import random
import time
from dotenv import load_dotenv

from core.limits import llm_max_attempts, llm_timeout_seconds
from core.metrics import metrics

load_dotenv()

local_model = 'gemma4:e2b' # Local model to use for inference
GEMINI_MODEL = "gemini-3-flash-preview"

llm_logger = logging.getLogger("agent.llm")


# Final outcome ("ok" or the error type) of the most recent LLM calls,
# newest last; /system/status reports degraded when all of them failed.
RECENT_LLM_CALLS = 5
_recent_outcomes = deque(maxlen=RECENT_LLM_CALLS)


def recent_llm_failure():
    """The last error type if each of the last RECENT_LLM_CALLS calls
    failed, else None (also None until that many calls were made)."""
    outcomes = list(_recent_outcomes)
    if len(outcomes) == RECENT_LLM_CALLS and "ok" not in outcomes:
        return outcomes[-1]
    return None


# Seconds to wait before the 2nd, 3rd... attempt (plus up to 25% jitter).
LLM_RETRY_DELAYS = (1.0, 2.0, 4.0)


def is_transient_llm_error(error: BaseException) -> bool:
    """True for failures that may pass if tried again: the provider is
    overloaded (5xx), rate-limiting (429), or the network timed out."""
    if isinstance(error, genai_errors.ServerError):
        return True
    if isinstance(error, genai_errors.ClientError):
        return getattr(error, "code", None) == 429
    if isinstance(error, ollama.ResponseError):
        status = getattr(error, "status_code", None)
        return status == 429 or (isinstance(status, int) and status >= 500)
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError,
                              TimeoutError, ConnectionError))


def _llm_call(provider, model, prompt, call):
    """Run call(), retrying temporary failures, and log and count each try.

    Up to AGENT_LLM_MAX_ATTEMPTS tries; only transient errors (see
    is_transient_llm_error) are tried again. Only the prompt's length is
    logged, never its text.
    """
    attempts = llm_max_attempts()
    for attempt in range(1, attempts + 1):
        start = time.perf_counter()
        try:
            with metrics.timer("llm_calls", provider=provider, model=model):
                reply = call()
            break
        except Exception as error:
            retry = attempt < attempts and is_transient_llm_error(error)
            llm_logger.warning(
                "LLM call %s %s failed after %.0fms: %s (prompt %d chars, "
                "attempt %d of %d%s)",
                provider, model, (time.perf_counter() - start) * 1000,
                type(error).__name__, len(prompt), attempt, attempts,
                ", retrying" if retry else "",
            )
            if not retry:
                _recent_outcomes.append(type(error).__name__)
                raise
            metrics.observe(
                "llm_retries", 0, provider=provider, model=model,
                error=type(error).__name__,
            )
            delay = LLM_RETRY_DELAYS[min(attempt - 1, len(LLM_RETRY_DELAYS) - 1)]
            time.sleep(delay * (1 + random.random() / 4))
    _recent_outcomes.append("ok")
    llm_logger.info(
        "LLM call %s %s ok in %.0fms (prompt %d chars, reply %d chars)",
        provider, model, (time.perf_counter() - start) * 1000,
        len(prompt), len(reply or ""),
    )
    return reply

def _gemini_client():
    return genai.Client(
        api_key=os.getenv("GEMINI_API_KEY"),
        http_options=types.HttpOptions(
            timeout=int(llm_timeout_seconds() * 1000)
        ),
    )


def _ollama_client():
    return ollama.Client(timeout=llm_timeout_seconds())


def geminiAI (prompt:str)->str:
    '''
    Gemini 3 flash preview receives a promt and return the answer in a string
    '''
    # The client gets the API key from the environment variable `GEMINI_API_KEY`.
    def call():
        # Keep the client in a variable for the whole call: the SDK closes
        # its HTTP connection when the client object is garbage-collected,
        # so `_gemini_client().models.generate_content(...)` fails with
        # "client has been closed" before the request is sent.
        client = _gemini_client()
        response = client.models.generate_content(
            model=GEMINI_MODEL, contents=prompt
        )
        return response.text

    return _llm_call("gemini", GEMINI_MODEL, prompt, call)

def geminiEmbed (document):

    client = _gemini_client()
    result = client.models.embed_content(
        model="gemini-embedding-2-preview",
        contents= document
    )
    return result.embeddings[0].values

def ollamaAI (prompt:str)->str:
    '''
    Ollama receives a promt and return the answer in a string
    '''
    def call():
        response = _ollama_client().generate(
            model=local_model,
            prompt=prompt,
        )
        return response['response']

    return _llm_call("ollama", local_model, prompt, call)

def ollamaEmbed (document):
    response = _ollama_client().embed(
        model=local_model,
        input=document
    )
    return response['embedding']