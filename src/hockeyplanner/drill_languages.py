"""Store language-neutral drill records and project text for the current viewer."""

from flask import has_request_context

from .i18n import language_tag


def upgrade_drill(drill: dict) -> dict:
    """All drills created before multilingual editing were written in French."""
    if "translations" in drill or "original_language" in drill:
        return drill
    data = dict(drill)
    text = {"title": data.pop("title", ""), "description": data.pop("description", "")}
    return {**data, "original_language": "fr", "translations": {"fr": text}}


def localized_drill(drill: dict) -> dict:
    """Include a read-only projection for existing renderers, never for storage."""
    data = upgrade_drill(drill)
    language = language_tag().split("-")[0] if has_request_context() else data["original_language"]
    texts = data["translations"]
    return {**data, "description": "", **texts.get(language, texts[data["original_language"]])}


def localized_record(record: dict) -> dict:
    if "activities" in record:
        return {**record, "activities": [localized_drill(d) for d in record["activities"]]}
    return localized_drill(record)


def copied_drill(drill: dict, new_id: str) -> dict:
    data = upgrade_drill(drill)
    data = {k: v for k, v in data.items() if k not in ("title", "description")}
    prefixes = {"fr": "Copie de :", "en": "Copy of :"}
    return {
        **data,
        "id": new_id,
        "translations": {
            code: {**text, "title": f"{prefixes[code]} {text['title']}"[:120].rstrip()}
            for code, text in data["translations"].items()
        },
    }
