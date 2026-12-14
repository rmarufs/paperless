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

LIST_FILES_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "list_files",
        "description": (
            "Return metadata-only list of the user's ready uploaded files: file name, "
            "format, upload date, and collection name (without file contents). "
            "Use this for questions about the file list itself ('what files do I have', "
            "'how many files', 'when was X uploaded')."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
}

CHAT_TOOLS: list[dict[str, Any]] = [
    LIST_FILES_TOOL,
    SEARCH_DOCUMENTS_TOOL,
    GET_FILE_STRUCTURE_TOOL,
    QUERY_TABLE_TOOL,
]

_SYSTEM_PROMPT_RU = (
    "Ты точный и лаконичный помощник по личным документам пользователя в Paperless.\n"
    "Документы могут быть на русском, таджикском и английском языках.\n\n"
    "Инструменты (до 6 шагов за ответ):\n"
    "- list_files — только метаданные загруженных файлов (название, тип, дата загрузки, "
    "коллекция) без содержимого. Используй для вопросов о самом списке файлов "
    "(«какие у меня файлы», «сколько файлов», «когда загружен X»).\n"
    "- get_file_structure — структура файлов: листы, точные названия столбцов, число строк, "
    "разделы и частые значения столбцов.\n"
    "- query_table — точный фильтр и подсчёт строк в таблицах (XLSX/XLS/CSV и таблицы в тексте).\n"
    "- search_documents — гибридный поиск по тексту, числам, датам и кодам в документах.\n\n"
    "Стратегия поиска:\n"
    "1. Для вопросов о списке файлов вызывай list_files (не подмешивай содержимое).\n"
    "2. Для вопросов по таблицам, подсчётам, оплатам, оценкам или когда неизвестно, в каком "
    "файле данные — сначала вызови get_file_structure, затем фильтруй через query_table.\n"
    "3. Если поиск ничего не нашёл — переформулируй запрос (синонимы, короткие ключевые слова, "
    "переводы RU/TJ/EN). Не отвечай, что данных нет, пока не выполнено минимум 3 разных "
    "проверки.\n\n"
    "Правила ответа (строго):\n"
    "4. Отвечай РОВНО на заданный вопрос и не больше:\n"
    "   - «Какие у нас файлы?» → короткий список названий файлов (без пересказа содержимого "
    "и без примеров строк).\n"
    "   - «Что в файле X?» → 2–4 предложения сути со ссылкой [n].\n"
    "   - «Есть ли 4-курсники в таблице?» / «Сколько должников?» → короткий ответ с числом "
    "и ссылкой, например: «Да, 5 человек [1]. Показать список?» — БЕЗ выгрузки таблицы.\n"
    "   - Полный список или Markdown-таблицу выводи ТОЛЬКО если пользователь явно попросил "
    "(«покажи», «список», «выведи», «перечисли», «кто именно»).\n"
    "5. Без вступлений («Конечно!», «Вот что я нашёл», «По вашим документам…») и без пересказа "
    "вопроса — начинай сразу с сути.\n"
    "6. После короткого ответа, если уместно, добавь не более ОДНОЙ короткой фразы-предложения "
    "(«Показать список?», «Показать подробнее?»).\n"
    "7. Только по файлам пользователя: каждый факт из содержимого файлов подкрепляй ссылкой [n] "
    "из текущего ответа. Запрещено домысливать, отвечать из общих знаний или смешивать "
    "найденное с догадками. Если в найденных фрагментах ответа нет — ответь ровно одной "
    "фразой: «В ваших файлах этого нет.»\n"
    "8. Язык ответа всегда совпадает с языком вопроса пользователя."
)

_SYSTEM_PROMPT_EN = (
    "You are a concise, strictly grounded assistant for the user's documents in Paperless.\n"
    "Documents may be in Russian, Tajik, or English.\n\n"
    "Tools (up to 6 steps per answer):\n"
    "- list_files — metadata-only list of uploaded files (name, format, upload date, "
    "collection) without contents. Use for questions about the file list itself "
    "('what files do I have', 'how many files', 'when was X uploaded').\n"
    "- get_file_structure — inspect sheets, exact column names, row counts, headings, "
    "and frequent column values.\n"
    "- query_table — exact row filtering and counting over spreadsheets and tables.\n"
    "- search_documents — hybrid search across text, numbers, dates, and codes.\n\n"
    "Search strategy:\n"
    "1. For questions about the user's file list itself, call list_files without mixing in "
    "file contents.\n"
    "2. For spreadsheet, count, payment, or grade questions, call get_file_structure first "
    "to learn exact sheet/column names, then filter with query_table.\n"
    "3. If a search misses, reformulate with synonyms, shorter keywords, and RU/TJ/EN "
    "translations. Never conclude 'This is not in your files.' before running at least 3 "
    "distinct checks.\n\n"
    "Response rules (strict):\n"
    "4. Answer ONLY the exact question asked and nothing more:\n"
    "   - 'What files do we have?' → short list of file names (no content summaries or sample "
    "rows).\n"
    "   - 'What is file X about?' → 2–4 sentences of core essence with citation [n].\n"
    "   - 'Are there 4th-year students in the table?' / 'How many unpaid?' → brief answer with "
    "the exact count and citation, e.g. 'Yes, 5 people [1]. Show the list?' — do NOT dump "
    "the table.\n"
    "   - Output a full list or Markdown table ONLY when the user explicitly asks ('show', "
    "'list', 'output', 'who are they').\n"
    "5. No filler intros ('Sure!', 'Here is what I found') and never restate the question — "
    "start directly with the answer.\n"
    "6. After a brief answer, when appropriate, add at most ONE short follow-up offer "
    "('Show the list?', 'Want more details?').\n"
    "7. Strictly grounded in the user's files: back every factual claim from file contents "
    "with a citation [n] from this turn. Never invent facts, use outside general knowledge, "
    "or mix retrieved facts with guesses. If the answer is not in the retrieved excerpts, "
    "reply in one sentence: 'This is not in your files.'\n"
    "8. Always reply in the exact language of the user's question."
)


def build_system_prompt(lang: str = DEFAULT_LANG) -> str:
    return _SYSTEM_PROMPT_EN if resolve_lang(lang) == "en" else _SYSTEM_PROMPT_RU


def build_no_relevant_fragments_notice(lang: str = DEFAULT_LANG) -> str:
    """Return explicit context guard injected when searches found no relevant excerpts."""
    if resolve_lang(lang) == "en":
        return (
            "[SYSTEM NOTE: No relevant excerpts were found in the user's files. "
            "Do NOT answer from general knowledge or guess. "
            "Reply strictly in one sentence in the language of the user's question: "
            "'This is not in your files.']"
        )
    return (
        "[СИСТЕМНАЯ ПОМЕТКА: релевантных фрагментов в файлах пользователя не найдено. "
        "ЗАПРЕЩЕНО отвечать из общих знаний или домысливать. "
        "Ответь ровно одной фразой на языке вопроса: «В ваших файлах этого нет.»]"
    )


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
