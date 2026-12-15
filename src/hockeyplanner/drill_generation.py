"""Generate and validate editable hockey drills with the configured AI service."""

import json
import logging
import os
import re
from base64 import b64encode
from math import ceil
from pathlib import Path
from threading import BoundedSemaphore
from time import time
from typing import get_args
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import ValidationError
from sqlalchemy import delete

from .database import DrillGenerationPause, conflict_insert
from .models import (
    DrillDraft,
    DrillGenerationRequest,
    DrillLevel,
    IceDivider,
    Marker,
    Movement,
    Station,
    overlapping_stations,
)

logger = logging.getLogger(__name__)
RINK_SIZES = {"full": (1000, 460), "half": (500, 460), "quarter": (500, 268)}
MARKER_TYPES = get_args(Marker.model_fields["type"].annotation)
MOVEMENT_TYPES = get_args(Movement.model_fields["type"].annotation)
MAX_ITEMS = 60
MAX_PATH_POINTS = 32
MAX_IMAGE_BYTES = 8 * 1024 * 1024
_generation_slot = BoundedSemaphore()


class DrillGenerationError(Exception):
    pass


class GenerationPaused(Exception):
    def __init__(self, reason: str, retry_at: int | None = None):
        self.reason = reason
        self.retry_at = retry_at


QUOTA_ERRORS = {
    "insufficient_quota",
    "credit_balance_exhausted",
    "billing_not_active",
    "billing_hard_limit_reached",
    "usage_limit_exceeded",
    "organization_usage_limit_exceeded",
    "project_spend_limit_exceeded",
    "organization_spend_limit_exceeded",
    "api_key_spend_limit_exceeded",
}
RATE_LIMITS = ("requests", "tokens", "project-tokens")
DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h|d)")


def _retry_delay(headers) -> int:
    if not headers:
        return 30
    retry = headers.get("Retry-After", "").strip()
    if retry.isascii() and retry.isdigit() and len(retry) <= 6:
        return max(1, int(retry))
    delays = []
    for limit in RATE_LIMITS:
        if headers.get(f"x-ratelimit-remaining-{limit}") not in (None, "0"):
            continue
        value = headers.get(f"x-ratelimit-reset-{limit}", "")
        parts = DURATION.findall(value)
        if parts and len(value) <= 40 and "".join(n + unit for n, unit in parts) == value:
            seconds = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
            delay = sum(float(n) * seconds[unit] for n, unit in parts)
            delays.append(min(86400, ceil(delay)))
    return max(1, max(delays, default=30))


def _openai_pause(error):
    try:
        payload = json.loads(error.read(65536))
        details = payload.get("error") or {}
        codes = (details.get("code"), details.get("type"))
    except AttributeError, ValueError, OSError:
        codes = ()
    if any(isinstance(code, str) and code in QUOTA_ERRORS for code in codes):
        return GenerationPaused("quota")
    if error.code == 429:
        return GenerationPaused("rate_limit", ceil(time()) + _retry_delay(error.headers))
    return None


class DrillGenerator:
    """Coordinate AI generation requests with persistent provider pause state."""

    def __init__(self, sessions):
        self.sessions = sessions

    def status(self) -> dict:
        if not configured_key():
            return {"state": "unconfigured"}
        with self.sessions() as session:
            pause = session.get(DrillGenerationPause, 1)
            if pause is None:
                return {"state": "available"}
            if pause.reason == "quota":
                return {"state": "quota"}
            remaining = ceil(pause.retry_at - time())
            return (
                {"state": "rate_limit", "retry_after": remaining}
                if remaining > 0
                else {"state": "available"}
            )

    def reset_quota(self) -> None:
        with self.sessions.begin() as session:
            session.execute(
                delete(DrillGenerationPause).where(DrillGenerationPause.reason == "quota")
            )

    def generate(
        self,
        details: DrillGenerationRequest,
        language: str,
        public_drills,
        image: tuple[str, bytes] | None = None,
    ) -> dict:
        """Check provider availability and return a validated draft for the editor."""
        if not _generation_slot.acquire(blocking=False):
            raise GenerationPaused("busy")
        try:
            state = self.status()
            if state["state"] != "available":
                raise GenerationPaused(state["state"])
            try:
                examples = [] if details.scope == "translate" else public_drills()
                return generate_drill(details, language, examples, image)
            except GenerationPaused as error:
                fields = {"reason": error.reason, "retry_at": error.retry_at}
                with self.sessions.begin() as session:
                    session.execute(
                        conflict_insert(session, DrillGenerationPause)
                        .values(id=1, **fields)
                        .on_conflict_do_update(index_elements=["id"], set_=fields)
                    )
                raise
        finally:
            _generation_slot.release()


def _object(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _schema():
    number = {"type": "number"}
    nullable_number = {"type": ["number", "null"]}
    levels = {"type": ["integer", "null"], "enum": [*get_args(DrillLevel), None]}
    point = _object({"x": number, "y": number})
    item = _object(
        {
            "type": {
                "type": "string",
                "enum": [*MARKER_TYPES, *MOVEMENT_TYPES, "station", "iceDivider"],
            },
            "x": number,
            "y": number,
            "team": {"type": ["string", "null"], "enum": ["A", "B", None]},
            "number": {"type": ["integer", "null"]},
            "rotation": nullable_number,
            "endX": nullable_number,
            "endY": nullable_number,
            "bendX": nullable_number,
            "bendY": nullable_number,
            "path": {"type": ["array", "null"], "items": point, "maxItems": MAX_PATH_POINTS},
            "width": nullable_number,
            "height": nullable_number,
            "hue": {"type": ["integer", "null"]},
        }
    )
    return _object(
        {
            "title": {"type": "string"},
            "description": {"type": "string"},
            "layout": {"type": "string", "enum": list(RINK_SIZES)},
            "min_level": levels,
            "max_level": levels,
            "items": {"type": "array", "items": item, "minItems": 1, "maxItems": MAX_ITEMS},
        }
    )


def _load_instructions() -> dict[str, str]:
    path = Path(__file__).with_name("prompts") / "ai_drill_generation_instruction.txt"
    sections = re.split(
        r"^\[([^\]\n]+)\]\s*$", path.read_text(encoding="utf-8"), flags=re.MULTILINE
    )
    prompts = {name: text.strip() for name, text in zip(sections[1::2], sections[2::2])}
    required = {
        "General",
        "Descriptions",
        "Image reference",
        "Draft revision",
        "Description-only revision",
        "Translation",
        "Bilingual",
    }
    if (
        sections[0].strip()
        or len(sections[1::2]) != len(required)
        or prompts.keys() != required
        or not all(prompts.values())
    ):
        raise ValueError(f"Expected one nonempty block for each section in {path.name}.")
    return prompts


INSTRUCTIONS = _load_instructions()


def image_media_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def configured_key() -> str:
    return os.getenv("HOCKEYPLANNER_OPENAI_API_KEY", "").strip()


def reference_drills(prompt: str, public_drills: list[dict]) -> list[dict]:
    """Select relevant published drills and their descriptions for generation context."""
    query = set(re.findall(r"\w+", prompt.casefold()))

    def relevance(entry):
        drill = entry["drill"]
        words = set(re.findall(r"\w+", f"{drill['title']} {drill['description']}".casefold()))
        levels = {
            f"u{level}"
            for level in get_args(DrillLevel)
            if (drill.get("min_level") or 0) <= level <= (drill.get("max_level") or 0)
        }
        return len(query & words) + 3 * len(query & levels) + 3 * (drill.get("layout") in query)

    return [
        {
            **{
                field: drill[field]
                for field in ("title", "layout", "min_level", "max_level")
                if field in drill
            },
            "description": drill["description"][:2400],
            "items": [
                dict(item, path=item["path"][:: max(1, len(item["path"]) // 8)][:8])
                if item.get("path")
                else item
                for item in drill["items"][:18]
            ],
        }
        for entry in sorted(public_drills, key=relevance, reverse=True)[:3]
        for drill in (entry["drill"],)
    ]


def _validated_draft(payload):
    if not isinstance(payload, dict):
        raise ValueError("Expected a drill object.")
    cleaned = dict(payload)
    cleaned["items"] = [
        {key: value for key, value in item.items() if value is not None}
        for item in payload["items"]
    ]
    drill = DrillDraft.model_validate(cleaned)
    drill.title = drill.title.strip()
    drill.description = drill.description.strip()
    if not 1 <= len(drill.title) <= 120 or not 1 <= len(drill.description) <= 8000:
        raise ValueError("Invalid title or description length.")
    if not 1 <= len(drill.items) <= MAX_ITEMS:
        raise ValueError("Invalid item count.")
    if overlapping_stations(drill.items):
        raise ValueError("Practice stations overlap.")
    width, height = RINK_SIZES[drill.layout]
    for item in drill.items:
        points = [(item.x, item.y)]
        if isinstance(item, Station):
            points.append((item.x + item.width, item.y + item.height))
        if isinstance(item, IceDivider):
            points.append((item.endX, item.endY))
        if isinstance(item, Movement):
            end = (item.endX, item.endY)
            points.append(end)
            if item.path is not None:
                path = [(point.x, point.y) for point in item.path]
                if (
                    item.bendX is not None
                    or not 2 <= len(path) <= MAX_PATH_POINTS
                    or path[0] != points[0]
                    or path[-1] != end
                    or any(a == b for a, b in zip(path, path[1:]))
                ):
                    raise ValueError("Invalid freehand movement.")
                points.extend(path)
            elif item.bendX is not None:
                points.append((item.bendX, item.bendY))
            if len(set(points)) < 2:
                raise ValueError("Movement has no length.")
        if not all(0 <= x <= width and 0 <= y <= height for x, y in points):
            raise ValueError("Item is outside the rink.")
        if item.type == "goal" and min(item.x, width - item.x, item.y, height - item.y) < 20:
            raise ValueError("Goal may be clipped by the rink boundary.")
    return drill.model_dump(mode="json", exclude_none=True, exclude={"id"})


def generate_drill(
    details: DrillGenerationRequest,
    language: str,
    public_drills: list[dict],
    image: tuple[str, bytes] | None = None,
) -> dict:
    """Request a structured draft and validate it before exposing it to the editor."""
    key = configured_key()
    try:
        current = (
            details.draft.model_dump(
                mode="json",
                exclude_none=True,
                include={"title", "description", "layout", "items", "min_level", "max_level"},
            )
            if details.draft is not None
            else None
        )
        query = (
            details.prompt
            if current is None
            else f"{details.prompt} {current['title']} {current['description'][:600]}"
        )
        context = {
            "request": details.prompt,
            "language": language,
            "public_examples": reference_drills(query, public_drills),
        }
        instructions = INSTRUCTIONS["General"] + "\n" + INSTRUCTIONS["Descriptions"]
        schema = _schema()
        if current is not None:
            context["current_draft"] = current
            instructions += "\n" + INSTRUCTIONS["Draft revision"]
        if details.scope == "description":
            fields = {"description": {"type": "string"}}
            if not current["title"].strip():
                fields["title"] = {"type": "string"}
            instructions += "\n" + INSTRUCTIONS["Description-only revision"]
            schema = _object(fields)
        target = "en" if language == "fr" else "fr"
        translated_text = _object({"title": {"type": "string"}, "description": {"type": "string"}})
        if details.scope == "translate":
            instructions = INSTRUCTIONS["Translation"]
            context = {
                "source_language": language,
                "target_language": target,
                "title": current["title"],
                "description": current["description"],
            }
            schema = translated_text
        elif details.bilingual:
            context["target_language"] = target
            instructions += "\n" + INSTRUCTIONS["Bilingual"]
            schema = _object({**schema["properties"], "translation": translated_text})
        text = json.dumps(context, ensure_ascii=False)
        body = {
            "model": os.getenv("HOCKEYPLANNER_OPENAI_MODEL", "").strip() or "gpt-4.1-mini",
            "store": False,
            "instructions": instructions,
            "input": text,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "hockey_drill",
                    "strict": True,
                    "schema": schema,
                }
            },
            "max_output_tokens": 9000,
        }
        if image:
            media_type, data = image
            body["instructions"] += "\n" + INSTRUCTIONS["Image reference"]
            body["input"] = [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": text},
                        {
                            "type": "input_image",
                            "detail": "high",
                            "image_url": (
                                f"data:{media_type};base64,{b64encode(data).decode('ascii')}"
                            ),
                        },
                    ],
                }
            ]
        request = Request(
            "https://api.openai.com/v1/responses",
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            },
        )
        with urlopen(request, timeout=45) as response:
            result = json.load(response)
        output = "".join(
            part["text"]
            for item in result["output"]
            if item["type"] == "message"
            for part in item["content"]
            if part["type"] == "output_text"
        )
        if result.get("status") != "completed" or not output:
            raise ValueError("Model did not complete a drill.")
        payload = json.loads(output)
        if not isinstance(payload, dict):
            raise ValueError("Expected an object.")
        translation = None
        if details.scope == "translate" or details.bilingual:
            text = payload if details.scope == "translate" else payload.pop("translation")
            if not isinstance(text, dict) or any(
                not isinstance(text[field], str) or not 1 <= len(text[field].strip()) <= limit
                for field, limit in (("title", 120), ("description", 8000))
            ):
                raise ValueError("Invalid translated drill text.")
            translation = {
                "language": target,
                "title": text["title"].strip(),
                "description": text["description"].strip(),
            }
        if details.scope == "translate":
            return {**current, "translation": translation}
        if details.scope == "description":
            description = payload["description"]
            if not isinstance(description, str) or not 1 <= len(description.strip()) <= 8000:
                raise ValueError("Invalid description.")
            title = current["title"]
            if not title.strip():
                title = payload["title"]
                if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
                    raise ValueError("Invalid title.")
                title = title.strip()
            draft = {**current, "title": title, "description": description.strip()}
        else:
            draft = _validated_draft(payload)
        if translation:
            draft["translation"] = translation
        return draft
    except HTTPError as error:
        with error:
            paused = _openai_pause(error)
        if paused:
            raise paused from None
        logger.warning("AI drill generation failed (HTTP %s).", error.code)
        raise DrillGenerationError from None
    except (URLError, OSError, ValidationError, ValueError, KeyError, TypeError) as error:
        logger.warning("AI drill generation failed (%s).", type(error).__name__)
        raise DrillGenerationError from None
