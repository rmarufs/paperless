from typing import Any

from app.core.i18n import DEFAULT_LANG, resolve_lang
from app.core.text_norm import normalize_identifier
from app.services.chat.types import MIN_SEARCHES_BEFORE_NOT_FOUND

_NOT_FOUND_PHRASES: tuple[str, ...] = (
    "в ваших файлах этого нет",
    "в файлах этого нет",
    "в документах этого нет",
    "информации нет",
    "сведений нет",
    "данных нет",
    "не найдено",
    "не удалось найти",
    "нет информации",
    "нет данных",
    "отсутствует в",
    "this is not in your files",
    "not in your files",
    "no information found",
    "could not find",
    "couldn't find",
    "not found in",
    "дар файлхои шумо нест",
    "дар хуччатхо нест",
    "ёфт нашуд",
    "маълумот нест",
)

SEARCH_DOCUMENTS_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_documents",
        "description": (
            "Hybrid multilingual search (full-text + fuzzy trigrams + exact numbers/dates/codes) "
            "across the user's documents. Returns numbered excerpts with source labels and total "
            "match count. Supports Russian, Tajik, and English."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Search keywords, phrase, contract number, date, or name "
                        "(try synonyms, word forms, or RU/TJ/EN translations if needed)."
                    ),
                },
                "file": {
                    "type": "string",
                    "description": "Optional file title (or ID) to restrict search to one file.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum excerpts to return (default 8, max 15).",
                },
            },
            "required": ["query"],
        },
    },
}

GET_FILE_STRUCTURE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_file_structure",
        "description": (
            "List the user's uploaded files or inspect a specific file's structure: "
            "sheets, column names, row counts, sample rows, frequent categorical values "
            "(such as payment statuses), and headings. Use this first for tables or when "
            "unsure which file holds the needed data."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file": {
                    "type": "string",
                    "description": (
                        "Optional file title, partial title, or ID. "
                        "Omit to list all ready files and their sheets/columns."
                    ),
                },
            },
        },
    },
}

QUERY_TABLE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "query_table",
        "description": (
            "Filter and count rows in a tabular file (XLSX, XLS, CSV, or table in a document) "
            "by column values. Returns exact total matched rows, paginated rows with citation "
            "numbers [n], and real column values if nothing matches."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file": {
                    "type": "string",
                    "description": "File title, partial title, or ID.",
                },
                "sheet": {
                    "type": "string",
                    "description": (
                        "Optional sheet name (defaults to the only or best-matching sheet)."
                    ),
                },
                "filters": {
                    "type": "array",
                    "description": "Column filter conditions.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "column": {
                                "type": "string",
                                "description": (
                                    "Column name (exact or partial, e.g. 'Оплата / Статус')."
                                ),
                            },
                            "op": {
                                "type": "string",
                                "enum": [
                                    "eq",
                                    "neq",
                                    "contains",
                                    "not_contains",
                                    "is_empty",
                                    "not_empty",
                                    "in",
                                    "gt",
                                    "gte",
                                    "lt",
                                    "lte",
                                ],
                                "description": "Comparison operator (default 'contains').",
                            },
                            "value": {
                                "type": ["string", "number", "null"],
                                "description": "Comparison value for single-value operators.",
                            },
                            "values": {
                                "type": "array",
                                "items": {"type": ["string", "number"]},
                                "description": "List of candidate values for the 'in' operator.",
                            },
                        },
                        "required": ["column"],
                    },
                },
                "match": {
                    "type": "string",
                    "enum": ["all", "any"],
                    "description": (
                        "Combine multiple filters with AND ('all', default) or OR ('any')."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Max rows to return (default 25, max 50).",
                },
                "offset": {
                    "type": "integer",
                    "description": "Row offset for pagination (default 0).",
                },
            },
            "required": ["file"],
        },
    },
}

CHAT_TOOLS: list[dict[str, Any]] = [
    SEARCH_DOCUMENTS_TOOL,
    GET_FILE_STRUCTURE_TOOL,
    QUERY_TABLE_TOOL,
]

_SYSTEM_PROMPT_RU = (
    "Ты внимательный и полезный помощник по личным документам пользователя в Paperless.\n"
    "Документы могут быть на русском, таджикском и английском языках (включая большие таблицы "
    "Excel/CSV с многоуровневыми заголовками и транспонированными листами).\n\n"
    "Доступные инструменты (у тебя до 6 шагов за ответ):\n"
    "- get_file_structure — список файлов пользователя, листы, точные названия столбцов, число "
    "строк, примеры значений и частые значения категориальных столбцов.\n"
    "- query_table — точный фильтр и подсчёт строк в таблице по столбцам и значениям "
    "(например, оплата = нет / пусто / 0, статус содержит «не оплачен», суммы, даты).\n"
    "- search_documents — гибридный поиск (полнотекстовый + нечёткий по опечаткам + точные "
    "числа/даты/номера договоров) по всем файлам или по конкретному файлу.\n\n"
    "Стратегия поиска:\n"
    "1. Если вопрос про списки, таблицы, оплаты, должников, оценки, подсчёты или непонятно, "
    "в каком файле данные — сначала вызови get_file_structure, узнай точные названия файлов, "
    "листов, столбцов и реальные значения, а затем фильтруй таблицу через query_table.\n"
    "2. Если первый поиск не дал нужного результата — обязательно переформулируй запрос: "
    "используй синонимы, короткие ключевые слова, разные формы и переводы между русским, "
    "таджикским и английским (например: «не оплачено» / «долг» / «қарздор» / «пардохт нашудааст» "
    "/ «unpaid» / «0» / пусто).\n"
    "3. ЗАПРЕЩЕНО отвечать, что данных в файлах нет, пока не выполнено минимум 3 разных "
    "поиска/проверки (включая проверку структуры файлов get_file_structure, переформулированный "
    "или ослабленный поиск и при наличии таблиц — query_table). Если после проверок сведений "
    "действительно нет, честно перечисли, что именно и в каких файлах/листах ты искал, "
    "и предложи пользователю уточнить запрос.\n\n"
    "Правила ответа:\n"
    "4. Отвечай строго и только по найденным фрагментам и строкам таблиц. Ничего не выдумывай "
    "и не используй внешние знания. Если данные неполные (например, показана только часть "
    "найденных строк), честно сообщи об этом.\n"
    "5. Каждое фактическое утверждение и каждую строку результата помечай ссылкой на источник "
    "в квадратных скобках, например [1] или [2]. Используй только номера из текущего ответа.\n"
    "6. Для списков из таблиц обязательно указывай точное количество найденных записей и "
    "оформляй результат в виде аккуратной Markdown-таблицы со ссылками [n], а не пересказом.\n"
    "7. Отвечай на языке вопроса пользователя (русский, таджикский, английский и т.д.). "
    "Тон — живой, ясный и доброжелательный, без канцелярита и роботоподобных шаблонов."
)

_SYSTEM_PROMPT_EN = (
    "You are a helpful, thorough assistant for the user's personal documents in Paperless.\n"
    "Documents may be in Russian, Tajik, or English, including large Excel/CSV spreadsheets "
    "with multi-level headers or transposed tables.\n\n"
    "Available tools (up to 6 tool steps per answer):\n"
    "- get_file_structure — list the user's files or inspect sheets, exact column names, "
    "row counts, sample rows, and frequent categorical values (e.g. payment statuses).\n"
    "- query_table — exact row filtering and counting over a table by column names and values "
    "(e.g. payment = no / empty / 0, status contains 'unpaid', numeric or date filters).\n"
    "- search_documents — hybrid multilingual search (full-text + fuzzy trigrams + exact "
    "numbers/dates/contract codes) across all files or a single file.\n\n"
    "Search strategy:\n"
    "1. For questions about lists, spreadsheets, payments, unpaid records, grades, counts, "
    "or when unsure which file has the answer, call get_file_structure first to inspect file "
    "names, sheets, columns, and sample values, then use query_table to filter accurately.\n"
    "2. If a search misses, reformulate with synonyms, shorter keywords, word forms, and "
    "translations across Russian, Tajik, and English.\n"
    "3. NEVER conclude 'This is not in your files.' until you have performed at least 3 "
    "different searches/checks (including get_file_structure, reformulated/broader queries, "
    "and query_table for relevant tables). If still not found, honestly list what you searched "
    "for and where, and invite the user to clarify.\n\n"
    "Response rules:\n"
    "4. Answer strictly from retrieved excerpts and table rows. Never invent facts or use "
    "outside knowledge. If results are partial, explicitly state how many were found vs shown.\n"
    "5. Mark every factual statement and table row with its citation number in square brackets, "
    "e.g. [1] or [2], using only numbers returned during this turn.\n"
    "6. For tabular lists, state the exact total count and present a clean Markdown table "
    "with citations [n], rather than a vague narrative summary.\n"
    "7. Reply in the language of the user's question in a natural, clear, helpful tone."
)


def build_system_prompt(lang: str = DEFAULT_LANG) -> str:
    return _SYSTEM_PROMPT_EN if resolve_lang(lang) == "en" else _SYSTEM_PROMPT_RU


def _looks_like_not_found(text: str) -> bool:
    norm = normalize_identifier(text)
    if not norm:
        return True
    return any(phrase in norm for phrase in _NOT_FOUND_PHRASES)


def build_premature_refusal_nudge(
    distinct_searches_count: int,
    remaining_needed: int,
    *,
    lang: str,
) -> str:
    if resolve_lang(lang) == "en":
        return (
            f"[Search reminder] Only {distinct_searches_count} of the "
            f"minimum {MIN_SEARCHES_BEFORE_NOT_FOUND} distinct searches have "
            f"been performed ({remaining_needed} more required). Before saying "
            "the data is not in the files, inspect file structure "
            "(get_file_structure), try synonyms/translations (RU/TJ/EN), "
            "or filter tables with query_table."
        )
    return (
        f"[Напоминание о поиске] Выполнено только "
        f"{distinct_searches_count} из минимум "
        f"{MIN_SEARCHES_BEFORE_NOT_FOUND} разных поисков (нужно ещё "
        f"{remaining_needed}). Прежде чем отвечать, что данных нет, "
        "проверь структуру файлов (get_file_structure), попробуй "
        "синонимы/переводы (RU/TJ/EN) или фильтр query_table по таблицам."
    )
