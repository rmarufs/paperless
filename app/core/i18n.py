import json
from collections.abc import Callable
from pathlib import Path
from typing import Literal

SupportedLang = Literal["ru", "en"]
SupportedTheme = Literal["light", "dark", "system"]

DEFAULT_LANG: SupportedLang = "ru"
DEFAULT_THEME: SupportedTheme = "system"
SUPPORTED_LANGS: tuple[SupportedLang, ...] = ("ru", "en")
SUPPORTED_THEMES: tuple[SupportedTheme, ...] = ("system", "light", "dark")

_I18N_DIR = Path(__file__).resolve().parents[1] / "static" / "i18n"


def _load_locale_file(lang: SupportedLang) -> dict[str, str]:
    file_path = _I18N_DIR / f"{lang}.json"
    raw_data = json.loads(file_path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict):
        msg = f"Invalid i18n file structure in {file_path}"
        raise ValueError(msg)
    return {str(k): str(v) for k, v in raw_data.items()}


TRANSLATIONS: dict[SupportedLang, dict[str, str]] = {
    "ru": _load_locale_file("ru"),
    "en": _load_locale_file("en"),
}


def resolve_lang(value: str | None) -> SupportedLang:
    if value == "en":
        return "en"
    return "ru"


def resolve_theme(value: str | None) -> SupportedTheme:
    if value == "light":
        return "light"
    if value == "dark":
        return "dark"
    return "system"


def t(key: str, lang: str = DEFAULT_LANG) -> str:
    resolved = resolve_lang(lang)
    return TRANSLATIONS[resolved].get(key, key)


def make_translator(lang: str = DEFAULT_LANG) -> Callable[[str], str]:
    resolved = resolve_lang(lang)

    def _translate(key: str) -> str:
        return TRANSLATIONS[resolved].get(key, key)

    return _translate
