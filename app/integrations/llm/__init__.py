from app.core.config import Settings
from app.integrations.llm.fake import FakeLLMProvider, FakeLLMStep, FakeRecordedCall
from app.integrations.llm.openrouter import OpenRouterProvider
from app.integrations.llm.types import (
    LLMDone,
    LLMError,
    LLMErrorCode,
    LLMEvent,
    LLMProvider,
    LLMTextDelta,
    LLMToolCall,
    LLMUsageEvent,
)


def create_llm_provider(app_settings: Settings) -> LLMProvider:
    if app_settings.LLM_PROVIDER == "fake":
        if app_settings.ENV == "production":
            msg = "FakeLLMProvider is forbidden when ENV is 'production'."
            raise ValueError(msg)
        return FakeLLMProvider(mode=app_settings.FAKE_LLM_MODE or "scripted")
    return OpenRouterProvider(
        api_key=app_settings.OPENROUTER_API_KEY,
        models=app_settings.llm_model_list,
        timeout_seconds=app_settings.LLM_TIMEOUT_SECONDS,
        base_url=app_settings.OPENROUTER_BASE_URL,
        app_url=app_settings.APP_BASE_URL,
    )


__all__ = [
    "FakeLLMProvider",
    "FakeLLMStep",
    "FakeRecordedCall",
    "LLMDone",
    "LLMError",
    "LLMErrorCode",
    "LLMEvent",
    "LLMProvider",
    "LLMTextDelta",
    "LLMToolCall",
    "LLMUsageEvent",
    "OpenRouterProvider",
    "create_llm_provider",
]
