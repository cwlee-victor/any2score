"""Multi-provider multimodal LLM client (Gemini, OpenAI / OpenAI-compatible, Anthropic)."""

from __future__ import annotations

import base64
import mimetypes
from abc import ABC, abstractmethod
from pathlib import Path

import httpx
from PIL import Image

from any2score.config import Settings


class LLMError(RuntimeError):
    """Raised when an LLM provider call fails or is misconfigured."""


class LLMClient(ABC):
    provider_name: str
    model_name: str

    @abstractmethod
    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path] | None = None,
        json_mode: bool = True,
    ) -> str:
        """Generate text (optionally multimodal with images and JSON output mode)."""


def _encode_image_b64(path: Path) -> tuple[str, str]:
    mime, _ = mimetypes.guess_type(str(path))
    mime = mime or "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return mime, b64


class GeminiLLMClient(LLMClient):
    def __init__(self, api_key: str, model: str = "gemini-2.5-pro") -> None:
        from google import genai

        self.provider_name = "gemini"
        self.model_name = model
        self._client = genai.Client(api_key=api_key)

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path] | None = None,
        json_mode: bool = True,
    ) -> str:
        from google.genai import types

        contents: list[object] = [user_prompt]
        for img_path in image_paths or []:
            contents.append(Image.open(img_path))

        config_kwargs: dict[str, object] = {
            "system_instruction": system_prompt,
            "temperature": 0.2,
        }
        if json_mode:
            config_kwargs["response_mime_type"] = "application/json"

        resp = self._client.models.generate_content(
            model=self.model_name,
            contents=contents,
            config=types.GenerateContentConfig(**config_kwargs),
        )
        text = getattr(resp, "text", None)
        if not text:
            raise LLMError("Gemini returned an empty response.")
        return text


class OpenAILLMClient(LLMClient):
    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o",
        base_url: str | None = None,
    ) -> None:
        from openai import OpenAI

        self.provider_name = "openai-compatible" if base_url else "openai"
        self.model_name = model
        kwargs: dict[str, object] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = OpenAI(**kwargs)

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path] | None = None,
        json_mode: bool = True,
    ) -> str:
        user_content: list[dict[str, object]] = [{"type": "text", "text": user_prompt}]
        for img_path in image_paths or []:
            mime, b64 = _encode_image_b64(img_path)
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content if image_paths else user_prompt},
        ]

        kwargs: dict[str, object] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": 0.2,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        try:
            resp = self._client.chat.completions.create(**kwargs)  # type: ignore[arg-type]
        except Exception:
            if json_mode:
                # Some OpenAI-compatible servers don't support response_format=json_object
                kwargs.pop("response_format", None)
                resp = self._client.chat.completions.create(**kwargs)  # type: ignore[arg-type]
            else:
                raise

        content = resp.choices[0].message.content
        if not content:
            raise LLMError(f"{self.provider_name} returned an empty response.")
        return content


class AnthropicLLMClient(LLMClient):
    def __init__(self, api_key: str, model: str = "claude-3-7-sonnet-latest") -> None:
        self.provider_name = "anthropic"
        self.model_name = model
        self._api_key = api_key

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path] | None = None,
        json_mode: bool = True,
    ) -> str:
        blocks: list[dict[str, object]] = []
        for img_path in image_paths or []:
            mime, b64 = _encode_image_b64(img_path)
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": mime,
                        "data": b64,
                    },
                }
            )
        prompt_text = user_prompt
        if json_mode:
            prompt_text += "\n\nRespond with ONLY valid JSON matching the ScoreSpec schema."
        blocks.append({"type": "text", "text": prompt_text})

        payload = {
            "model": self.model_name,
            "max_tokens": 8192,
            "temperature": 0.2,
            "system": system_prompt,
            "messages": [{"role": "user", "content": blocks}],
        }
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(
                "https://api.anthropic.com/v1/messages",
                headers=headers,
                json=payload,
            )
        if resp.status_code >= 400:
            raise LLMError(f"Anthropic API error {resp.status_code}: {resp.text[:500]}")
        data = resp.json()
        texts = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
        out = "".join(texts).strip()
        if not out:
            raise LLMError("Anthropic returned an empty response.")
        return out


def create_llm_client(
    settings: Settings,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> LLMClient:
    """Instantiate the selected LLM provider client from Settings and CLI overrides."""
    chosen = (provider or settings.provider or "gemini").strip().lower()

    if chosen == "gemini":
        if not settings.gemini_api_key:
            raise LLMError(
                "GEMINI_API_KEY is not set. Add it to .env, switch --provider, "
                "or run in Antigravity agent mode (`any2score fetch` + `any2score validate` + `any2score build`)."
            )
        return GeminiLLMClient(
            api_key=settings.gemini_api_key,
            model=model or settings.gemini_model,
        )

    if chosen in {"openai", "openai-compatible"}:
        api_key = settings.openai_api_key or ("local-no-key" if (base_url or settings.openai_base_url) else None)
        if not api_key:
            raise LLMError("OPENAI_API_KEY is not set. Add it to .env or pass --base-url for a local endpoint.")
        return OpenAILLMClient(
            api_key=api_key,
            model=model or settings.openai_model,
            base_url=base_url or settings.openai_base_url,
        )

    if chosen == "anthropic":
        if not settings.anthropic_api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set. Add it to .env.")
        return AnthropicLLMClient(
            api_key=settings.anthropic_api_key,
            model=model or settings.anthropic_model,
        )

    raise LLMError(
        f"Unknown provider '{chosen}'. Supported providers: gemini, openai, openai-compatible, anthropic."
    )
