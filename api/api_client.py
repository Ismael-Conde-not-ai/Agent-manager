from google import genai  # noqa: I001
from google.genai import types
import ollama
import os
from dotenv import load_dotenv

from core.limits import llm_timeout_seconds

load_dotenv()

local_model = 'gemma4:e2b' # Local model to use for inference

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
    client = _gemini_client()

    response = client.models.generate_content(
        model="gemini-3-flash-preview", contents=prompt
    )
    return response.text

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
    response = _ollama_client().generate(
        model=local_model,
        prompt=prompt,
    )
    return response['response']

def ollamaEmbed (document):
    response = _ollama_client().embed(
        model=local_model,
        input=document
    )
    return response['embedding']