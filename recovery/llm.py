"""One place that decides which chat model the system uses.

Switch with LLM_PROVIDER in .env: "gemini" (free Google AI Studio key) or "ollama" (local).
Every agent calls get_llm(), so changing model never touches agent code.
"""
from recovery import config


def get_llm():
    if config.LLM_PROVIDER == "ollama":
        from langchain_ollama import ChatOllama            # pip install langchain-ollama
        return ChatOllama(model=config.OLLAMA_MODEL, temperature=0)
    from langchain_google_genai import ChatGoogleGenerativeAI   # reads GOOGLE_API_KEY
    return ChatGoogleGenerativeAI(model=config.GEMINI_MODEL, temperature=0, max_retries=2)
