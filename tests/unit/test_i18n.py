import json
from pathlib import Path

from app.core.i18n import TRANSLATIONS, make_translator, resolve_lang, resolve_theme, t

_I18N_DIR = Path(__file__).resolve().parents[2] / "app" / "static" / "i18n"


def test_ru_and_en_json_have_identical_keys_and_non_empty_values() -> None:
    ru_data = json.loads((_I18N_DIR / "ru.json").read_text(encoding="utf-8"))
    en_data = json.loads((_I18N_DIR / "en.json").read_text(encoding="utf-8"))

    assert isinstance(ru_data, dict)
    assert isinstance(en_data, dict)
    assert len(ru_data) > 0
    assert set(ru_data.keys()) == set(en_data.keys())

    for key, value in ru_data.items():
        assert isinstance(value, str), f"ru.json key '{key}' is not a string"
        assert value.strip() != "", f"ru.json key '{key}' is empty"

    for key, value in en_data.items():
        assert isinstance(value, str), f"en.json key '{key}' is not a string"
        assert value.strip() != "", f"en.json key '{key}' is empty"

    assert set(TRANSLATIONS["ru"].keys()) == set(TRANSLATIONS["en"].keys())


def test_t_returns_translation_for_requested_language_and_key_when_missing() -> None:
    assert t("nav.home", "ru") == "Главная"
    assert t("nav.home", "en") == "Home"
    assert t("nav.files") == "Файлы"
    assert t("missing.translation.key", "ru") == "missing.translation.key"
    assert t("missing.translation.key", "en") == "missing.translation.key"

    translate_en = make_translator("en")
    assert translate_en("nav.files") == "Files"
    assert translate_en("unknown.key") == "unknown.key"


def test_resolve_lang_and_theme_defaults() -> None:
    assert resolve_lang(None) == "ru"
    assert resolve_lang("ru") == "ru"
    assert resolve_lang("en") == "en"
    assert resolve_lang("de") == "ru"

    assert resolve_theme(None) == "system"
    assert resolve_theme("system") == "system"
    assert resolve_theme("light") == "light"
    assert resolve_theme("dark") == "dark"
    assert resolve_theme("invalid") == "system"
