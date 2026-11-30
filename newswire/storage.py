"""Async SQLite persistence layer for articles, source state, briefings, and deliveries."""

from __future__ import annotations

import json
import time
from pathlib import Path

import aiosqlite

from .models import BriefingDocument, BriefingRecord, RawArticle, SourceState, StoredArticle

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS source_state (
    source_key           TEXT PRIMARY KEY,
    etag                 TEXT,
    last_modified        TEXT,
    last_poll_at         INTEGER,
    last_success_at      INTEGER,
    last_http_status     INTEGER,
    last_entry_count     INTEGER DEFAULT 0,
    consecutive_failures INTEGER DEFAULT 0,
    last_error           TEXT
);

CREATE TABLE IF NOT EXISTS articles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key       TEXT NOT NULL UNIQUE,
    source_key      TEXT NOT NULL,
    canonical_url   TEXT NOT NULL,
    title           TEXT NOT NULL,
    author          TEXT,
    published_ts    INTEGER NOT NULL,
    fetched_ts      INTEGER NOT NULL,
    tags_json       TEXT NOT NULL DEFAULT '[]',
    summary_text    TEXT NOT NULL DEFAULT '',
    content_text    TEXT NOT NULL DEFAULT '',
    cover_image_url TEXT,
    is_paid         INTEGER NOT NULL DEFAULT 0,
    is_sponsored    INTEGER NOT NULL DEFAULT 0,
    filter_status   TEXT NOT NULL,
    filter_reason   TEXT,
    briefed_in_id   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_articles_pub ON articles(published_ts DESC);
CREATE INDEX IF NOT EXISTS idx_articles_status_pub ON articles(filter_status, published_ts DESC);
CREATE INDEX IF NOT EXISTS idx_articles_briefed ON articles(briefed_in_id);

CREATE TABLE IF NOT EXISTS briefings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    edition_date    TEXT NOT NULL,
    created_ts      INTEGER NOT NULL,
    status          TEXT NOT NULL,
    scanned_count   INTEGER NOT NULL DEFAULT 0,
    passed_count    INTEGER NOT NULL DEFAULT 0,
    item_count      INTEGER NOT NULL DEFAULT 0,
    document_json   TEXT NOT NULL,
    rendered_path   TEXT
);
CREATE INDEX IF NOT EXISTS idx_briefings_date ON briefings(edition_date DESC, id DESC);

CREATE TABLE IF NOT EXISTS deliveries (
    briefing_id     INTEGER NOT NULL,
    umo             TEXT NOT NULL,
    delivered_ts    INTEGER NOT NULL,
    status          TEXT NOT NULL,
    error           TEXT,
    PRIMARY KEY (briefing_id, umo)
);
"""


class NewswireStorage:
    """Async SQLite repository backed by WAL mode."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("NewswireStorage is not initialized. Call initialize() first.")
        return self._conn

    async def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._conn.executescript(_SCHEMA_SQL)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    # ---- source_state ----

    async def get_source_state(self, source_key: str) -> SourceState | None:
        cur = await self.conn.execute(
            "SELECT * FROM source_state WHERE source_key = ?",
            (source_key,),
        )
        row = await cur.fetchone()
        await cur.close()
        return self._row_to_source_state(row) if row else None

    async def list_source_states(self) -> dict[str, SourceState]:
        cur = await self.conn.execute("SELECT * FROM source_state")
        rows = await cur.fetchall()
        await cur.close()
        return {row["source_key"]: self._row_to_source_state(row) for row in rows}

    async def record_source_poll(
        self,
        source_key: str,
        *,
        ok: bool,
        poll_ts: int,
        status_code: int | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        entry_count: int = 0,
        error: str | None = None,
    ) -> None:
        existing = await self.get_source_state(source_key)
        if ok:
            consecutive_failures = 0
            last_success_at = poll_ts
            final_etag = etag if etag is not None else (existing.etag if existing else None)
            final_lm = (
                last_modified
                if last_modified is not None
                else (existing.last_modified if existing else None)
            )
            final_error = None
        else:
            consecutive_failures = (existing.consecutive_failures if existing else 0) + 1
            last_success_at = existing.last_success_at if existing else None
            final_etag = existing.etag if existing else None
            final_lm = existing.last_modified if existing else None
            final_error = error

        await self.conn.execute(
            """
            INSERT INTO source_state (
                source_key, etag, last_modified, last_poll_at, last_success_at,
                last_http_status, last_entry_count, consecutive_failures, last_error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_key) DO UPDATE SET
                etag = excluded.etag,
                last_modified = excluded.last_modified,
                last_poll_at = excluded.last_poll_at,
                last_success_at = excluded.last_success_at,
                last_http_status = excluded.last_http_status,
                last_entry_count = excluded.last_entry_count,
                consecutive_failures = excluded.consecutive_failures,
                last_error = excluded.last_error
            """,
            (
                source_key,
                final_etag,
                final_lm,
                poll_ts,
                last_success_at,
                status_code,
                entry_count,
                consecutive_failures,
                final_error,
            ),
        )
        await self.conn.commit()

    # ---- articles ----

    async def upsert_articles(
        self,
        items: list[tuple[RawArticle, str, str | None]],
    ) -> tuple[int, int, int]:
        """Insert newly discovered articles idempotently.

        Returns (inserted_count, inserted_passed_count, inserted_filtered_count).
        """
        inserted = 0
        passed = 0
        filtered = 0
        for article, filter_status, filter_reason in items:
            cur = await self.conn.execute(
                """
                INSERT OR IGNORE INTO articles (
                    dedup_key, source_key, canonical_url, title, author,
                    published_ts, fetched_ts, tags_json, summary_text, content_text,
                    cover_image_url, is_paid, is_sponsored, filter_status, filter_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    article.dedup_key,
                    article.source_key,
                    article.canonical_url,
                    article.title,
                    article.author,
                    article.published_ts,
                    article.fetched_ts,
                    json.dumps(article.tags, ensure_ascii=False),
                    article.summary_text,
                    article.content_text,
                    article.cover_image_url,
                    int(article.is_paid),
                    int(article.is_sponsored),
                    filter_status,
                    filter_reason,
                ),
            )
            if cur.rowcount and cur.rowcount > 0:
                inserted += 1
                if filter_status == "passed_rule":
                    passed += 1
                else:
                    filtered += 1
            await cur.close()
        await self.conn.commit()
        return inserted, passed, filtered

    async def get_candidate_articles(
        self,
        *,
        since_ts: int,
        exclude_briefed_since_ts: int,
        limit: int,
        enabled_sources: list[str] | None = None,
        allow_edition_date: str | None = None,
    ) -> list[StoredArticle]:
        """Load recent rule-passed articles not already covered in the last 72h.

        When ``allow_edition_date`` is given (e.g. during a same-day ``force`` rerun),
        articles that were only briefed in that edition date remain eligible again,
        while articles briefed in prior editions within the 72h window stay excluded.
        """
        source_clause = ""
        source_params: list = []
        if enabled_sources:
            placeholders = ",".join("?" for _ in enabled_sources)
            source_clause = f"AND a.source_key IN ({placeholders})"
            source_params.extend(enabled_sources)

        if allow_edition_date:
            params: list = [
                since_ts,
                allow_edition_date,
                exclude_briefed_since_ts,
                allow_edition_date,
                *source_params,
                limit,
            ]
            query = f"""
                SELECT a.*
                FROM articles a
                LEFT JOIN briefings ab ON ab.id = a.briefed_in_id
                WHERE a.filter_status = 'passed_rule'
                  AND a.published_ts >= ?
                  AND (a.briefed_in_id IS NULL OR ab.edition_date = ?)
                  AND a.canonical_url NOT IN (
                      SELECT b_art.canonical_url
                      FROM articles b_art
                      INNER JOIN briefings b ON b.id = b_art.briefed_in_id
                      WHERE b.created_ts >= ?
                        AND b.edition_date != ?
                  )
                  {source_clause}
                ORDER BY a.published_ts DESC, a.id DESC
                LIMIT ?
            """
        else:
            params = [since_ts, exclude_briefed_since_ts, *source_params, limit]
            query = f"""
                SELECT a.*
                FROM articles a
                WHERE a.filter_status = 'passed_rule'
                  AND a.published_ts >= ?
                  AND a.briefed_in_id IS NULL
                  AND a.canonical_url NOT IN (
                      SELECT b_art.canonical_url
                      FROM articles b_art
                      INNER JOIN briefings b ON b.id = b_art.briefed_in_id
                      WHERE b.created_ts >= ?
                  )
                  {source_clause}
                ORDER BY a.published_ts DESC, a.id DESC
                LIMIT ?
            """
        cur = await self.conn.execute(query, params)
        rows = await cur.fetchall()
        await cur.close()
        return [self._row_to_article(row) for row in rows]

    async def count_recent_articles(self, since_ts: int) -> tuple[int, int, int]:
        """Return (total, passed_rule, filtered_rule) for articles published >= since_ts."""
        cur = await self.conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN filter_status = 'passed_rule' THEN 1 ELSE 0 END) AS passed,
                SUM(CASE WHEN filter_status != 'passed_rule' THEN 1 ELSE 0 END) AS filtered
            FROM articles
            WHERE published_ts >= ?
            """,
            (since_ts,),
        )
        row = await cur.fetchone()
        await cur.close()
        if not row:
            return 0, 0, 0
        return int(row["total"] or 0), int(row["passed"] or 0), int(row["filtered"] or 0)

    # ---- briefings ----

    async def save_briefing(
        self,
        *,
        edition_date: str,
        created_ts: int,
        status: str,
        scanned_count: int,
        passed_count: int,
        document: BriefingDocument,
        briefed_article_ids: list[int],
    ) -> BriefingRecord:
        item_count = len(document.headlines) + len(document.briefs)
        doc_json = document.model_dump_json()

        cur = await self.conn.execute(
            """
            INSERT INTO briefings (
                edition_date, created_ts, status, scanned_count,
                passed_count, item_count, document_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                edition_date,
                created_ts,
                status,
                scanned_count,
                passed_count,
                item_count,
                doc_json,
            ),
        )
        briefing_id = int(cur.lastrowid)
        await cur.close()

        unique_ids = sorted({int(aid) for aid in briefed_article_ids})
        if unique_ids:
            placeholders = ",".join("?" for _ in unique_ids)
            await self.conn.execute(
                f"""
                UPDATE articles
                SET briefed_in_id = ?
                WHERE id IN ({placeholders})
                  AND (
                      briefed_in_id IS NULL
                      OR briefed_in_id IN (SELECT id FROM briefings WHERE edition_date = ?)
                  )
                """,
                [briefing_id, *unique_ids, edition_date],
            )
        await self.conn.commit()

        return BriefingRecord(
            id=briefing_id,
            edition_date=edition_date,
            created_ts=created_ts,
            status=status,
            scanned_count=scanned_count,
            passed_count=passed_count,
            item_count=item_count,
            document=document,
            rendered_path=None,
        )

    async def get_latest_briefing(
        self,
        edition_date: str | None = None,
    ) -> BriefingRecord | None:
        if edition_date:
            cur = await self.conn.execute(
                """
                SELECT * FROM briefings
                WHERE edition_date = ? AND status = 'ready'
                ORDER BY id DESC LIMIT 1
                """,
                (edition_date,),
            )
        else:
            cur = await self.conn.execute(
                """
                SELECT * FROM briefings
                WHERE status = 'ready'
                ORDER BY id DESC LIMIT 1
                """
            )
        row = await cur.fetchone()
        await cur.close()
        return self._row_to_briefing(row) if row else None

    async def list_recent_briefings(
        self,
        *,
        since_ts: int,
        exclude_edition_date: str | None = None,
        limit: int = 5,
    ) -> list[BriefingRecord]:
        """Return the latest ready briefing per prior edition_date within ``since_ts``."""
        params: list = [since_ts]
        exclude_clause = ""
        if exclude_edition_date:
            exclude_clause = "AND edition_date != ?"
            params.append(exclude_edition_date)
        params.append(limit)

        cur = await self.conn.execute(
            f"""
            SELECT b.*
            FROM briefings b
            INNER JOIN (
                SELECT edition_date, MAX(id) AS max_id
                FROM briefings
                WHERE status = 'ready'
                  AND created_ts >= ?
                  {exclude_clause}
                GROUP BY edition_date
            ) latest ON b.id = latest.max_id
            ORDER BY b.edition_date DESC, b.id DESC
            LIMIT ?
            """,
            params,
        )
        rows = await cur.fetchall()
        await cur.close()
        return [self._row_to_briefing(row) for row in rows]

    async def update_rendered_path(
        self,
        briefing_id: int,
        rendered_path: str | None,
    ) -> None:
        await self.conn.execute(
            "UPDATE briefings SET rendered_path = ? WHERE id = ?",
            (rendered_path, briefing_id),
        )
        await self.conn.commit()

    # ---- deliveries ----

    async def has_delivered(self, briefing_id: int, umo: str) -> bool:
        cur = await self.conn.execute(
            "SELECT status FROM deliveries WHERE briefing_id = ? AND umo = ?",
            (briefing_id, umo),
        )
        row = await cur.fetchone()
        await cur.close()
        return bool(row and row["status"] == "sent")

    async def record_delivery(
        self,
        *,
        briefing_id: int,
        umo: str,
        delivered_ts: int,
        status: str,
        error: str | None = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO deliveries (briefing_id, umo, delivered_ts, status, error)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(briefing_id, umo) DO UPDATE SET
                delivered_ts = excluded.delivered_ts,
                status = excluded.status,
                error = excluded.error
            """,
            (briefing_id, umo, delivered_ts, status, error),
        )
        await self.conn.commit()

    # ---- maintenance ----

    async def prune_old_data(
        self,
        retention_days: int = 30,
        now_ts: int | None = None,
    ) -> int:
        cutoff = int(now_ts if now_ts is not None else time.time()) - retention_days * 86400
        cur_a = await self.conn.execute("DELETE FROM articles WHERE fetched_ts < ?", (cutoff,))
        deleted = cur_a.rowcount or 0
        await cur_a.close()
        await self.conn.execute(
            "DELETE FROM deliveries WHERE briefing_id IN (SELECT id FROM briefings WHERE created_ts < ?)",
            (cutoff,),
        )
        await self.conn.execute("DELETE FROM briefings WHERE created_ts < ?", (cutoff,))
        await self.conn.commit()
        return deleted

    # ---- row converters ----

    @staticmethod
    def _row_to_source_state(row: aiosqlite.Row) -> SourceState:
        return SourceState(
            source_key=row["source_key"],
            etag=row["etag"],
            last_modified=row["last_modified"],
            last_poll_at=row["last_poll_at"],
            last_success_at=row["last_success_at"],
            last_http_status=row["last_http_status"],
            last_entry_count=int(row["last_entry_count"] or 0),
            consecutive_failures=int(row["consecutive_failures"] or 0),
            last_error=row["last_error"],
        )

    @staticmethod
    def _row_to_article(row: aiosqlite.Row) -> StoredArticle:
        try:
            tags = json.loads(row["tags_json"] or "[]")
        except json.JSONDecodeError:
            tags = []
        return StoredArticle(
            id=int(row["id"]),
            dedup_key=row["dedup_key"],
            source_key=row["source_key"],
            canonical_url=row["canonical_url"],
            title=row["title"],
            author=row["author"],
            published_ts=int(row["published_ts"]),
            fetched_ts=int(row["fetched_ts"]),
            tags=tags if isinstance(tags, list) else [],
            summary_text=row["summary_text"] or "",
            content_text=row["content_text"] or "",
            cover_image_url=row["cover_image_url"],
            is_paid=bool(row["is_paid"]),
            is_sponsored=bool(row["is_sponsored"]),
            filter_status=row["filter_status"],
            filter_reason=row["filter_reason"],
            briefed_in_id=row["briefed_in_id"],
        )

    @staticmethod
    def _row_to_briefing(row: aiosqlite.Row) -> BriefingRecord:
        doc = BriefingDocument.model_validate_json(row["document_json"])
        return BriefingRecord(
            id=int(row["id"]),
            edition_date=row["edition_date"],
            created_ts=int(row["created_ts"]),
            status=row["status"],
            scanned_count=int(row["scanned_count"] or 0),
            passed_count=int(row["passed_count"] or 0),
            item_count=int(row["item_count"] or 0),
            document=doc,
            rendered_path=row["rendered_path"],
        )
