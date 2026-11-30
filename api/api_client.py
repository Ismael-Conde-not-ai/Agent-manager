from google import genai  # noqa: I001
from google.genai import types
import logging
import ollama
import os
import time
from dotenv import load_dotenv

from core.limits import llm_timeout_seconds
from core.metrics import metrics

load_dotenv()

local_model = 'gemma4:e2b' # Local model to use for inference
GEMINI_MODEL = "gemini-3-flash-preview"

llm_logger = logging.getLogger("agent.llm")


def _llm_call(provider, model, prompt, call):
    """Run call(), logging and counting model, duration and outcome.

    Only the prompt's length is logged, never its text.
    """
    start = time.perf_counter()
    with metrics.timer("llm_calls", provider=provider, model=model):
        try:
            reply = call()
        except Exception as error:
            llm_logger.warning(
                "LLM call %s %s failed after %.0fms: %s (prompt %d chars)",
                provider, model, (time.perf_counter() - start) * 1000,
                type(error).__name__, len(prompt),
            )
            raise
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