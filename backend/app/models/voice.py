from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.ids import new_id
from app.db.base import Base
from app.models.core import now


class Voice(Base):
    """A cached catalog entry, or a clone we created."""

    __tablename__ = "voices"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    provider: Mapped[str] = mapped_column(String(32), index=True)
    provider_voice_id: Mapped[str] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(160))
    languages: Mapped[list] = mapped_column(JSON, default=list)
    gender: Mapped[str] = mapped_column(String(12), default="")
    age: Mapped[str] = mapped_column(String(24), default="")
    accent: Mapped[str] = mapped_column(String(48), default="")
    preview_url: Mapped[str] = mapped_column(String(500), default="")
    licence: Mapped[str] = mapped_column(String(255), default="")
    caps: Mapped[dict] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(12), default="library")  # library|clone
    in_account: Mapped[bool] = mapped_column(Boolean, default=True)
    project_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    owner_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    shared: Mapped[bool] = mapped_column(Boolean, default=True)
    favourite: Mapped[bool] = mapped_column(Boolean, default=False)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    notes: Mapped[str] = mapped_column(Text, default="")
    consent_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cps: Mapped[float] = mapped_column(Float, default=0.0)  # calibrated characters per second
    last_used: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=now)


class VoiceAssignment(Base):
    __tablename__ = "voice_assignments"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    speaker_id: Mapped[str] = mapped_column(ForeignKey("speakers.id", ondelete="CASCADE"), index=True)
    lang: Mapped[str] = mapped_column(String(12))
    voice_id: Mapped[str] = mapped_column(String(32))


class CloneConsent(Base):
    __tablename__ = "clone_consents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    speaker_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consenter: Mapped[str] = mapped_column(String(160))
    scope: Mapped[str] = mapped_column(String(255))
    document_key: Mapped[str] = mapped_column(String(120), default="")
    recorded_by: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(default=now)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class OverlapGroup(Base):
    __tablename__ = "overlap_groups"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    start_ms: Mapped[int] = mapped_column(BigInteger)
    end_ms: Mapped[int] = mapped_column(BigInteger)


class Take(Base):
    __tablename__ = "takes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), index=True)
    audio_id: Mapped[str] = mapped_column(String(32))
    label: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class TrackAssignment(Base):
    __tablename__ = "track_assignments"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    track_id: Mapped[str] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), index=True)
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), index=True)


class Glossary(Base):
    __tablename__ = "glossaries"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    src_lang: Mapped[str] = mapped_column(String(12))
    dst_lang: Mapped[str] = mapped_column(String(12))
    entries: Mapped[list] = mapped_column(JSON, default=list)


class Pronunciation(Base):
    __tablename__ = "pronunciations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    word: Mapped[str] = mapped_column(String(120))
    say: Mapped[str] = mapped_column(String(160))


class VoiceLibraryItem(Base):
    __tablename__ = "voice_library_items"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    voice_id: Mapped[str] = mapped_column(ForeignKey("voices.id", ondelete="CASCADE"), index=True)
    added_by: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(default=now)
    usage_count: Mapped[int] = mapped_column(Integer, default=0)
    spend_usd: Mapped[float] = mapped_column(Float, default=0.0)


_ = (BigInteger,)
