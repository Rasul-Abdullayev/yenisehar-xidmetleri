import json
from os import environ
from pathlib import Path

from openai import OpenAI, OpenAIError
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]


class AgentError(Exception):
    pass


def openai_settings():
    key = environ.get("OpenAI_API_KEY", "").strip()
    model = environ.get("OpenAI_MODEL", "").strip()
    if not key or not model:
        raise AgentError("OpenAI konfiqurasiyası tamamlanmayıb.")
    return key, model


def decide(client: OpenAI, model, agent, schema, context):
    prompt = (ROOT / "prompts" / f"{agent}.md").read_text(encoding="utf-8")
    try:
        result = client.responses.parse(
            model=model,
            input=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            text_format=schema,
            max_output_tokens=1200,
            store=False,
        )
    except (OpenAIError, ValidationError) as error:
        raise AgentError(f"OpenAI cavabı alınmadı ({type(error).__name__}).") from error
    if result.output_parsed is None:
        raise AgentError("Agent etibarlı JSON qərarı qaytarmadı.")
    return result.output_parsed
