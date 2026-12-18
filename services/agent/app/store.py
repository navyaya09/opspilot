"""Incident storage (its own Postgres database, "agent"; SQLite in tests)."""

import re
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Float, String, Text, create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(primary_key=True)
    # One incident per alert firing: alertname + Alertmanager fingerprint + startsAt.
    dedup_key: Mapped[str] = mapped_column(String(300), unique=True)
    source: Mapped[str] = mapped_column(String(20))  # alertmanager | manual
    status: Mapped[str] = mapped_column(String(20), default="investigating")  # -> diagnosed | failed
    alert_name: Mapped[str] = mapped_column(String(200), index=True)
    labels: Mapped[dict] = mapped_column(JSON, default=dict)
    annotations: Mapped[dict] = mapped_column(JSON, default=dict)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    root_cause_category: Mapped[str | None] = mapped_column(String(40))
    summary: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[list | None] = mapped_column(JSON)
    suggested_fix: Mapped[str | None] = mapped_column(Text)
    runbook_used: Mapped[str | None] = mapped_column(String(200))
    attempts: Mapped[int] = mapped_column(default=0)
    github_issue_url: Mapped[str | None] = mapped_column(String(500))
    error: Mapped[str | None] = mapped_column(Text)
    # The evidence and prompt the diagnosis was based on (for review and the Phase 5 benchmark).
    context: Mapped[dict | None] = mapped_column(JSON)

    def to_dict(self, full: bool = False) -> dict:
        iso = lambda dt: dt.isoformat() if dt else None  # noqa: E731
        data = {
            "id": self.id,
            "alert_name": self.alert_name,
            "source": self.source,
            "status": self.status,
            "starts_at": iso(self.starts_at),
            "created_at": iso(self.created_at),
            "completed_at": iso(self.completed_at),
            "root_cause_category": self.root_cause_category,
            "confidence": self.confidence,
            "summary": self.summary,
            "github_issue_url": self.github_issue_url,
        }
        if full:
            data |= {
                "dedup_key": self.dedup_key,
                "labels": self.labels,
                "annotations": self.annotations,
                "evidence": self.evidence or [],
                "suggested_fix": self.suggested_fix,
                "runbook_used": self.runbook_used,
                "attempts": self.attempts,
                "error": self.error,
                "context": self.context,
            }
        return data


def normalize_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = "postgresql://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def ensure_database(url: str) -> None:
    """Create the Postgres database named in the URL if it doesn't exist yet."""
    parsed = make_url(url)
    if not parsed.drivername.startswith("postgresql") or not parsed.database:
        return
    if not re.fullmatch(r"[A-Za-z0-9_]+", parsed.database):
        raise ValueError("database name may only contain letters, digits and underscores")
    admin = create_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": parsed.database}
            )
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    finally:
        admin.dispose()


class IncidentStore:
    def __init__(self, url: str) -> None:
        self.url = normalize_url(url)
        kwargs: dict = {"pool_pre_ping": True}
        if self.url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if self.url in ("sqlite://", "sqlite:///:memory:"):
                kwargs["poolclass"] = StaticPool
        self.engine = create_engine(self.url, **kwargs)
        self.session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def init(self) -> None:
        ensure_database(self.url)
        Base.metadata.create_all(self.engine)

    def create(self, dedup_key: str, source: str, alert: dict, starts_at: datetime | None) -> Incident | None:
        """Insert a new incident; return None if this alert firing was already recorded."""
        incident = Incident(
            dedup_key=dedup_key,
            source=source,
            alert_name=alert.get("labels", {}).get("alertname", "unknown"),
            labels=alert.get("labels", {}),
            annotations=alert.get("annotations", {}),
            starts_at=starts_at,
        )
        with self.session() as s:
            s.add(incident)
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                return None
            return incident

    def complete(self, incident_id: int, diagnosis: dict, context: dict, attempts: int) -> Incident:
        with self.session() as s:
            incident = s.get(Incident, incident_id)
            incident.status = "diagnosed"
            incident.completed_at = utcnow()
            incident.root_cause_category = diagnosis["root_cause_category"]
            incident.summary = diagnosis["summary"]
            incident.confidence = diagnosis["confidence"]
            incident.evidence = diagnosis["evidence"]
            incident.suggested_fix = diagnosis["suggested_fix"]
            incident.runbook_used = diagnosis["runbook_used"]
            incident.attempts = attempts
            incident.context = context
            s.commit()
            return incident

    def fail(self, incident_id: int, error: str) -> None:
        with self.session() as s:
            incident = s.get(Incident, incident_id)
            incident.status, incident.error, incident.completed_at = "failed", error[:2000], utcnow()
            s.commit()

    def set_issue_url(self, incident_id: int, url: str) -> None:
        with self.session() as s:
            s.get(Incident, incident_id).github_issue_url = url
            s.commit()

    def get(self, incident_id: int) -> Incident | None:
        with self.session() as s:
            return s.get(Incident, incident_id)

    def list(self, limit: int = 100) -> list[Incident]:
        with self.session() as s:
            return list(s.scalars(select(Incident).order_by(Incident.id.desc()).limit(limit)))
