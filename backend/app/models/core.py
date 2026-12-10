from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.ids import new_id
from app.db.base import Base


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="linguist")  # admin|coordinator|linguist|viewer
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(nullable=True)
    keymap: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=now)


class AuthSession(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    csrf: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(default=now)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    mode: Mapped[str] = mapped_column(String(24), default="ai_plus_linguist")
    source_lang: Mapped[str] = mapped_column(String(12), default="en")
    dub_lang: Mapped[str] = mapped_column(String(12), default="hi")
    subtitle_langs: Mapped[list] = mapped_column(JSON, default=list)
    state: Mapped[str] = mapped_column(String(24), default="created", index=True)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    glossary: Mapped[list] = mapped_column(JSON, default=list)
    pronunciations: Mapped[list] = mapped_column(JSON, default=list)
    non_speech_rules: Mapped[dict] = mapped_column(JSON, default=dict)
    media_asset_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    fps: Mapped[float] = mapped_column(Float, default=25.0)
    start_offset_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)
    segments: Mapped[list["Segment"]] = relationship(cascade="all, delete-orphan", back_populates="project")


class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="linguist")
    scope: Mapped[dict] = mapped_column(JSON, default=dict)  # {speaker_ids: [], start_ms, end_ms}


class MediaAsset(Base):
    __tablename__ = "media_assets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    storage_key: Mapped[str] = mapped_column(String(80))  # random name, never the user file name
    original_name: Mapped[str] = mapped_column(String(255), default="")
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    received: Mapped[int] = mapped_column(BigInteger, default=0)  # resumable offset persisted
    status: Mapped[str] = mapped_column(String(16), default="uploading")  # uploading|ready|invalid
    probe: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Speaker(Base):
    __tablename__ = "speakers"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(120), default="")
    gender: Mapped[str] = mapped_column(String(12), default="")
    age: Mapped[str] = mapped_column(String(24), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    voice_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    voice_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    color: Mapped[str] = mapped_column(String(9), default="#5b6cff")


class Track(Base):
    __tablename__ = "tracks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    type: Mapped[str] = mapped_column(String(24), default="main_character")
    color: Mapped[str] = mapped_column(String(9), default="#5b6cff")
    order: Mapped[int] = mapped_column(Integer, default=0)
    gain_db: Mapped[float] = mapped_column(Float, default=0.0)
    pan: Mapped[float] = mapped_column(Float, default=0.0)
    mute: Mapped[bool] = mapped_column(Boolean, default=False)
    solo: Mapped[bool] = mapped_column(Boolean, default=False)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    ducks_background: Mapped[bool] = mapped_column(Boolean, default=True)
    fx: Mapped[dict] = mapped_column(JSON, default=dict)


class Segment(Base):
    __tablename__ = "segments"
    __table_args__ = (Index("ix_seg_project_start", "project_id", "start_ms"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    speaker_id: Mapped[str | None] = mapped_column(ForeignKey("speakers.id", ondelete="SET NULL"), nullable=True, index=True)
    track_id: Mapped[str | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True)
    idx: Mapped[int] = mapped_column(Integer, default=0)
    start_ms: Mapped[int] = mapped_column(BigInteger)
    end_ms: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text, default="")  # source text
    translation: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(24), default="dialogue")  # dialogue|background_voice|effort_non_speech
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    status_reason: Mapped[str] = mapped_column(String(255), default="")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    delivery: Mapped[dict] = mapped_column(JSON, default=dict)
    voice_override_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    speed: Mapped[float] = mapped_column(Float, default=1.0)
    gain_db: Mapped[float] = mapped_column(Float, default=0.0)
    fx: Mapped[dict] = mapped_column(JSON, default=dict)  # instant tweaks: pitch, tempo, bass, treble (see app/audio/fx.py)
    overlap_group_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    suspect_overlap: Mapped[bool] = mapped_column(Boolean, default=False)
    cut_off_ms: Mapped[int] = mapped_column(Integer, default=0)
    fade_in_ms: Mapped[int] = mapped_column(Integer, default=0)
    fade_out_ms: Mapped[int] = mapped_column(Integer, default=0)
    audio_stale: Mapped[bool] = mapped_column(Boolean, default=True)
    active_audio_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    approved_revision: Mapped[int] = mapped_column(Integer, default=0)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    lock_user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lock_expires: Mapped[datetime | None] = mapped_column(nullable=True)
    assigned_to: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    words: Mapped[list] = mapped_column(JSON, default=list)
    fit: Mapped[dict] = mapped_column(JSON, default=dict)  # est_ms, measured_ms, tempo, rate, overrun_ms
    extra_translations: Mapped[dict] = mapped_column(JSON, default=dict)
    project: Mapped[Project] = relationship(back_populates="segments")

    @property
    def dur_ms(self) -> int:
        return int(self.end_ms - self.start_ms)


class SegmentRevision(Base):
    __tablename__ = "segment_revisions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    before: Mapped[dict] = mapped_column(JSON, default=dict)
    after: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class SegmentAudio(Base):
    __tablename__ = "segment_audio"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), index=True)
    storage_key: Mapped[str] = mapped_column(String(120))
    source: Mapped[str] = mapped_column(String(12), default="tts")  # tts|uploaded
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    text_hash: Mapped[str] = mapped_column(String(64), default="")
    voice_id: Mapped[str] = mapped_column(String(64), default="")
    provider: Mapped[str] = mapped_column(String(32), default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Comment(Base):
    __tablename__ = "comments"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    segment_id: Mapped[str | None] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id: Mapped[str] = mapped_column(String(32))
    parent_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16), default="comment")  # comment|change_request|marker
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=now)


class SubtitleTrack(Base):
    __tablename__ = "subtitle_tracks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    lang: Mapped[str] = mapped_column(String(12))
    kind: Mapped[str] = mapped_column(String(12), default="subtitle")  # source|dub|subtitle


class SubtitleCue(Base):
    __tablename__ = "subtitle_cues"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    track_id: Mapped[str] = mapped_column(ForeignKey("subtitle_tracks.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer)
    start_ms: Mapped[int] = mapped_column(BigInteger)
    end_ms: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text)
    segment_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
