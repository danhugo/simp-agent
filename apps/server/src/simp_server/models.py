"""Pydantic request bodies of the API routes."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from simp_agent.memory_store import DESC_MAX, MEM_ITEM_MAX


class PersonaIn(BaseModel):
    name: str = Field("", max_length=24)
    description: str = Field("", max_length=1000)
    instruction: str = Field("", max_length=800)   # the user's own words: tone only (fenced in the prompt)
    hat: str = Field("", max_length=8000)           # outfit slots: JS bodies of wear(p, H), see persona.py
    bottom: str = Field("", max_length=8000)
    face: str = Field("", max_length=8000)          # face paint: JS body of paint(lon, lat)
    profile: str = ""


class PersonaRoute(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    # earlier turns of this outfit chat, oldest first: [{"user": message, "reply": the JSON this router answered}]
    turns: list[dict[str, str]] = Field(default_factory=list, max_length=12)
    have: list[str] = Field(default_factory=list, max_length=3)      # pieces worn now
    profile: str


class PersonaAgent(BaseModel):
    # the outfit chat so far, oldest first, in the app's own shape:
    # {"role": "user", "content", "image"?} | {"role": "assistant", "content", "calls": [{"id", "slot", "code"}]}
    # | {"role": "tool", "id", "content", "error"?}
    messages: list[dict] = Field(min_length=1, max_length=80)
    profile: str


class OutfitIn(BaseModel):
    kind: str = Field("outfit", pattern="^(outfit|hat|bottom|face)$")  # a whole outfit, or one piece
    name: str = Field("", max_length=40)
    description: str = Field("", max_length=1000)
    hat: str = Field("", max_length=8000)
    bottom: str = Field("", max_length=8000)
    face: str = Field("", max_length=8000)


class PersonaGen(BaseModel):
    description: str = Field(min_length=1, max_length=1000)
    profile: str
    slot: str = Field(pattern="^(hat|bottom|face)$")
    other: str = Field("", max_length=16000)  # the pieces already designed (top and/or bottom), for matching style
    code: str = Field("", max_length=8000)   # with error: the code that failed a check, to be fixed
    error: str = Field("", max_length=2000)
    edit: str = Field("", max_length=1000)   # with code: a change the user asked for to that existing piece
    # the piece's earlier turns in this outfit chat, oldest first: [{"user": text, "code": answer}]; the first user
    # text is rebuilt here from description/other, so it stays byte-identical turn after turn (prompt cache)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=8)
    # a reference picture from the user, shrunk by the app: data:image/(png|jpeg|webp);base64,...
    image: str = Field("", max_length=1_500_000, pattern=r"^(data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+)?$")


class MemoryEdit(BaseModel):  # name is checked by the store (400): it also knows the reserved ones
    name: str | None = None  # missing: made from the description (never overwrites an existing fact)
    content: str = Field(min_length=1, max_length=MEM_ITEM_MAX)
    description: str | None = Field(None, max_length=DESC_MAX)
    level: int = Field(3, ge=1, le=5)


def mem_slug(text: str) -> str:
    """"Gia đình Sara" -> "gia-dinh-sara": ASCII-folded, a-z0-9 and -, at most 60 chars."""
    import unicodedata
    t = unicodedata.normalize("NFKD", text.lower().replace("đ", "d")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", t)[:60].strip("-") or "note"


class MemoryPatch(BaseModel):
    content: str | None = Field(None, min_length=1, max_length=MEM_ITEM_MAX)
    description: str | None = Field(None, max_length=DESC_MAX)
    level: int | None = Field(None, ge=1, le=5)

