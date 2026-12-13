"""Database schema. Plain SQLAlchemy types only, so it ports to Postgres later."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """Naive UTC timestamp, the form stored in the database."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Organisation(Base):
    __tablename__ = "organisations"

    ods_code: Mapped[str] = mapped_column(String(12), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(120))
    org_type: Mapped[str] = mapped_column(String(20))  # mh_trust | icb | any other label
    website: Mapped[str | None] = mapped_column(String(300))
    icb_name: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | closed
    successor_code: Mapped[str | None] = mapped_column(String(12))

    sources: Mapped[list[Source]] = relationship(back_populates="organisation", cascade="all, delete-orphan")
    documents: Mapped[list[Document]] = relationship(back_populates="organisation")

    @property
    def folder(self) -> str:
        return f"{self.ods_code}-{self.slug}"


class Source(Base):
    """One listing page (or set of pages) where an organisation publishes board papers."""

    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("ods_code", "url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ods_code: Mapped[str] = mapped_column(ForeignKey("organisations.ods_code"))
    url: Mapped[str] = mapped_column(String(600))
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(default=True)
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | ok | empty | blocked | error
    last_checked: Mapped[datetime | None] = mapped_column(DateTime)
    last_ok: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    last_count: Mapped[int] = mapped_column(Integer, default=0)

    organisation: Mapped[Organisation] = relationship(back_populates="sources")


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("ods_code", "url"), Index("ix_doc_org_date", "ods_code", "meeting_date"))

    id: Mapped[int] = mapped_column(primary_key=True)
    ods_code: Mapped[str] = mapped_column(ForeignKey("organisations.ods_code"))
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    url: Mapped[str] = mapped_column(String(1000))
    listing_url: Mapped[str | None] = mapped_column(String(600))
    title: Mapped[str] = mapped_column(String(400))
    kind: Mapped[str] = mapped_column(String(20), default="other")  # pack | agenda | minutes | item | other
    doc_type: Mapped[str] = mapped_column(String(30), default="board", server_default="board")  # key in document_types.yaml
    meeting_date: Mapped[date | None] = mapped_column(Date)
    date_source: Mapped[str | None] = mapped_column(String(20))  # link | context | url | content | manual
    # discovered -> fetched -> extracted -> analysed; or skipped | blocked | failed | duplicate
    status: Mapped[str] = mapped_column(String(20), default="discovered")
    error: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    bytes: Mapped[int | None] = mapped_column(Integer)
    file_ext: Mapped[str | None] = mapped_column(String(8))
    version: Mapped[int] = mapped_column(Integer, default=1)
    path: Mapped[str | None] = mapped_column(String(600))  # folder, relative to the corpus root
    page_count: Mapped[int | None] = mapped_column(Integer)
    ocr_pages: Mapped[int | None] = mapped_column(Integer)  # pages with no usable text layer
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime)
    analysed_at: Mapped[datetime | None] = mapped_column(DateTime)

    organisation: Mapped[Organisation] = relationship(back_populates="documents")
    pages: Mapped[list[Page]] = relationship(back_populates="document", cascade="all, delete-orphan")
    mentions: Mapped[list[Mention]] = relationship(back_populates="document", cascade="all, delete-orphan")


class Page(Base):
    __tablename__ = "pages"
    __table_args__ = (UniqueConstraint("document_id", "page_no"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    page_no: Mapped[int] = mapped_column(Integer)
    section: Mapped[str | None] = mapped_column(String(300))  # agenda item heading from PDF bookmarks
    text: Mapped[str] = mapped_column(Text)

    document: Mapped[Document] = relationship(back_populates="pages")


class Mention(Base):
    """One taxonomy term found on one page."""

    __tablename__ = "mentions"
    __table_args__ = (Index("ix_mention_org_theme", "ods_code", "theme"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    ods_code: Mapped[str] = mapped_column(String(12))
    meeting_date: Mapped[date | None] = mapped_column(Date)
    page_no: Mapped[int] = mapped_column(Integer)
    theme: Mapped[str] = mapped_column(String(40))
    term: Mapped[str] = mapped_column(String(120))
    count: Mapped[int] = mapped_column(Integer)
    weight: Mapped[float] = mapped_column(default=1.0)
    snippet: Mapped[str] = mapped_column(Text)
    money: Mapped[str | None] = mapped_column(String(200))  # £ figures found near the term

    document: Mapped[Document] = relationship(back_populates="mentions")


class Signal(Base):
    """A rule-based observation worth a human's attention."""

    __tablename__ = "signals"
    __table_args__ = (UniqueConstraint("ods_code", "signal_type", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ods_code: Mapped[str] = mapped_column(String(12), index=True)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    meeting_date: Mapped[date | None] = mapped_column(Date)
    signal_type: Mapped[str] = mapped_column(String(40))
    key: Mapped[str] = mapped_column(String(200))  # makes re-runs idempotent
    title: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str] = mapped_column(Text, default="")
    score: Mapped[float] = mapped_column(default=1.0)
    created: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PriorityHistory(Base):
    """Each organisation's priority score on the days a digest was written, to show movement."""

    __tablename__ = "priority_history"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    ods_code: Mapped[str] = mapped_column(String(12), primary_key=True)
    score: Mapped[float] = mapped_column()
    rank: Mapped[int] = mapped_column(Integer)


class NationalFile(Base):
    """One downloaded release of a national dataset."""

    __tablename__ = "national_files"
    __table_args__ = (UniqueConstraint("dataset", "url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    dataset: Mapped[str] = mapped_column(String(40), index=True)
    url: Mapped[str] = mapped_column(String(1000))
    release: Mapped[str | None] = mapped_column(String(300))  # release name as shown on the publisher's page
    release_url: Mapped[str | None] = mapped_column(String(600))
    path: Mapped[str] = mapped_column(String(600))  # relative to data/national
    sha256: Mapped[str] = mapped_column(String(64))
    bytes: Mapped[int] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    rows_loaded: Mapped[int] = mapped_column(Integer, default=0)


class Metric(Base):
    """One published figure for one organisation and period, read from a national dataset."""

    __tablename__ = "metrics"
    __table_args__ = (UniqueConstraint("dataset", "ods_code", "measure", "period"), Index("ix_metric_org", "ods_code", "dataset"))

    id: Mapped[int] = mapped_column(primary_key=True)
    dataset: Mapped[str] = mapped_column(String(40))
    ods_code: Mapped[str] = mapped_column(String(12))
    measure: Mapped[str] = mapped_column(String(80))
    label: Mapped[str] = mapped_column(String(300))
    period: Mapped[str] = mapped_column(String(20))  # as published, normalised to YYYY-MM-DD where possible
    value: Mapped[float] = mapped_column()
    file_id: Mapped[int | None] = mapped_column(ForeignKey("national_files.id", ondelete="CASCADE"))


class HostStat(Base):
    """What each website has tolerated: the pace reached and how often it pushed back."""

    __tablename__ = "host_stats"

    host: Mapped[str] = mapped_column(String(200), primary_key=True)
    delay: Mapped[float] = mapped_column(default=0.0)  # seconds between requests at the end of the last run
    floor: Mapped[float] = mapped_column(default=0.0)  # fastest pace allowed, raised each time the site pushes back
    crawl_delay: Mapped[float | None] = mapped_column()  # the site's own stated Crawl-delay, if any
    requests: Mapped[int] = mapped_column(Integer, default=0)
    throttled: Mapped[int] = mapped_column(Integer, default=0)  # HTTP 429/503
    dropped: Mapped[int] = mapped_column(Integer, default=0)  # timeouts and dropped connections
    blocked: Mapped[int] = mapped_column(Integer, default=0)  # refusals and bot challenges
    last_run_requests: Mapped[int] = mapped_column(Integer, default=0)
    last_run_rejections: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished: Mapped[datetime | None] = mapped_column(DateTime)
    command: Mapped[str] = mapped_column(String(200))
    summary: Mapped[dict] = mapped_column(JSON, default=dict)


class RunEvent(Base):
    __tablename__ = "run_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ods_code: Mapped[str | None] = mapped_column(String(12))
    stage: Mapped[str] = mapped_column(String(20))
    level: Mapped[str] = mapped_column(String(10))  # info | warn | error
    message: Mapped[str] = mapped_column(Text)
