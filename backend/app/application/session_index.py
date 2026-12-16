"""Session indexing, incremental reconciliation, search and recycle-bin use cases.

The three sync entry points (`reindex`, `sync_vendor`, `sync_session`) share ONE reconciliation
core (`_apply_changes` + `_reconcile_vendor`) instead of three hand-copied variants.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from app.application.audit import AuditLog
from app.application.mutation import MutationRecorder
from app.core.logging_system import get_logger, log_event
from app.infra.event_broker import RealtimeEventBroker
from app.infra.hub_db import HubDatabase
from app.models.ir import IRSession, IRSessionSummary
from app.vendors.contract import VendorPlugin
from app.vendors.registry import VendorRegistry

_logger = get_logger("hub")


@dataclass
class ReindexReport:
    indexed: dict[str, int] = field(default_factory=dict)
    moved_to_recycle_bin: dict[str, int] = field(default_factory=dict)


@dataclass
class _VendorOutcome:
    parsed: int = 0
    skipped: int = 0
    upserted: int = 0
    recycled: list[IRSessionSummary] = field(default_factory=list)


class SessionIndexService:
    def __init__(
        self,
        registry: VendorRegistry,
        db: HubDatabase,
        broker: RealtimeEventBroker,
        mutations: MutationRecorder,
        audit: AuditLog,
    ) -> None:
        self._registry = registry
        self._db = db
        self._broker = broker
        self._mutations = mutations
        self._audit = audit
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ events

    def _publish_upserted(self, vendor: str, sess: IRSession, summary: IRSessionSummary) -> None:
        self._broker.publish(
            "session.upserted",
            {"vendor": vendor, "session_id": sess.id, "summary": summary.model_dump()},
        )

    def _publish_recycled(self, vendor: str, summary: IRSessionSummary) -> None:
        self._broker.publish(
            "session.recycled",
            {"vendor": vendor, "session_id": summary.id, "summary": summary.model_dump()},
        )

    # ------------------------------------------------------------------ reconciliation core

    def _upsert_one(self, plugin: VendorPlugin, sess: IRSession, fp: str, *, publish: bool) -> bool:
        summary, changed = self._db.upsert_session(sess, source_fingerprint=fp)
        if changed and publish:
            log_event(
                _logger,
                logging.INFO,
                f"实时增量同步会话: {plugin.vendor}:{sess.id[:12]} ({sess.title[:36]})",
                event="realtime.session_upserted",
                vendor=plugin.vendor,
                context={"session_id": sess.id, "event_count": sess.event_count},
            )
            self._publish_upserted(plugin.vendor, sess, summary)
        return changed

    def _apply_changes(
        self,
        plugin: VendorPlugin,
        live_fps: dict[str, str],
        changed_ids: set[str],
        empty_ids: set[str],
        *,
        publish: bool,
    ) -> tuple[_VendorOutcome, list[tuple[str, str, bool]]]:
        """Load + upsert every changed id; mark ids that resolve to nothing as empty."""
        outcome = _VendorOutcome()
        fp_updates: list[tuple[str, str, bool]] = []
        loaded = plugin.load_sessions_by_ids(changed_ids) if changed_ids else {}
        for sid in sorted(changed_ids):
            fp = live_fps[sid]
            sess = loaded.get(sid)
            if sess is not None and sess.event_count > 0:
                if self._upsert_one(plugin, sess, fp, publish=publish):
                    outcome.upserted += 1
                empty_ids.discard(sid)
                fp_updates.append((sess.id, fp, False))
                if sid != sess.id:
                    fp_updates.append((sid, fp, False))
                outcome.parsed += 1
            else:
                empty_ids.add(sid)
                fp_updates.append((sid, fp, True))
        return outcome, fp_updates

    def _reconcile_vendor(self, plugin: VendorPlugin, live_fps: dict[str, str], *, publish: bool) -> _VendorOutcome:
        vendor = plugin.vendor
        known_fps, empty_ids = self._db.get_known_fingerprints(vendor)
        changed_ids = {sid for sid, fp in live_fps.items() if known_fps.get(sid) != fp}
        outcome, fp_updates = self._apply_changes(plugin, live_fps, changed_ids, empty_ids, publish=publish)
        outcome.skipped = max(0, len(live_fps) - len(changed_ids))
        self._db.save_known_fingerprints(vendor, fp_updates, prune_live_ids=set(live_fps))
        outcome.recycled = self._db.reconcile_vendor_sessions_detailed(vendor, set(live_fps) - empty_ids)
        if publish:
            for rec in outcome.recycled:
                log_event(
                    _logger,
                    logging.INFO,
                    f"检测到源端会话已删除，移入回收站: {vendor}:{rec.id[:12]}",
                    event="realtime.session_recycled",
                    vendor=vendor,
                    context={"session_id": rec.id},
                )
                self._publish_recycled(vendor, rec)
        return outcome

    def _full_rescan(self, plugin: VendorPlugin) -> tuple[int, int]:
        """Forced full parse (or plugins without fingerprint probing). Returns (indexed, recycled)."""
        vendor = plugin.vendor
        probe_map = plugin.probe_session_fingerprints() or {}
        full_sessions = plugin.load_all_sessions()
        live_ids: set[str] = set()
        fp_records: list[tuple[str, str, bool]] = []
        for full in full_sessions:
            live_ids.add(full.id)
            fp = probe_map.get(full.id, "")
            self._db.upsert_session(full, source_fingerprint=fp)
            if fp:
                fp_records.append((full.id, fp, False))
        for sid, fp in probe_map.items():
            if sid not in live_ids and fp:
                fp_records.append((sid, fp, True))
        if probe_map:
            self._db.save_known_fingerprints(vendor, fp_records, prune_live_ids=set(probe_map))
        recycled = self._db.reconcile_vendor_sessions(vendor, live_ids)
        return len(full_sessions), recycled

    # ------------------------------------------------------------------ public sync entry points

    def reindex(self, vendors: list[str] | None = None, *, force: bool = False) -> ReindexReport:
        """Reconcile the index with every (or the given) vendor's live data."""
        t0 = time.perf_counter()
        report = ReindexReport()
        plugins = [self._registry.get(v) for v in vendors] if vendors else self._registry.plugins()
        with self._audit.track("session.reindex"), self._lock:
            for plugin in plugins:
                vt0 = time.perf_counter()
                v = plugin.vendor
                live_fps = None if force else plugin.probe_session_fingerprints()
                if live_fps is not None:
                    outcome = self._reconcile_vendor(plugin, live_fps, publish=False)
                    report.indexed[v] = len(self._db.get_active_fingerprints(v))
                    report.moved_to_recycle_bin[v] = len(outcome.recycled)
                    log_event(
                        _logger,
                        logging.INFO,
                        f"完成 {v} 增量会话对账: 活跃 {report.indexed[v]} 条（增量解析 {outcome.parsed} 条，"
                        f"指纹跳过 {outcome.skipped} 条，移入回收站 {len(outcome.recycled)} 条）",
                        event="index.vendor_completed",
                        vendor=v,
                        duration_ms=(time.perf_counter() - vt0) * 1000.0,
                        context={
                            "indexed_count": report.indexed[v],
                            "parsed_count": outcome.parsed,
                            "skipped_unchanged": outcome.skipped,
                            "moved_to_recycle_bin": len(outcome.recycled),
                        },
                    )
                    continue
                indexed, recycled = self._full_rescan(plugin)
                report.indexed[v] = indexed
                report.moved_to_recycle_bin[v] = recycled
                log_event(
                    _logger,
                    logging.INFO,
                    f"完成 {v} 全量强制扫描，共索引 {indexed} 条活跃会话（移入回收站 {recycled} 条）",
                    event="index.vendor_completed",
                    vendor=v,
                    duration_ms=(time.perf_counter() - vt0) * 1000.0,
                    context={"indexed_count": indexed, "moved_to_recycle_bin": recycled},
                )

        log_event(
            _logger,
            logging.INFO,
            f"会话扫描与源端对账完成: active={report.indexed}, moved_to_recycle_bin={report.moved_to_recycle_bin}",
            event="index.all_completed",
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            context={"counts": report.indexed, "moved_to_recycle_bin": report.moved_to_recycle_bin},
        )
        self._broker.publish(
            "index.completed",
            {"counts": report.indexed, "moved_to_recycle_bin": report.moved_to_recycle_bin},
        )
        return report

    def sync_vendor(self, vendor: str) -> int:
        """Fingerprint-diff sync of one vendor (triggered by catalogue-level file changes)."""
        plugin = self._registry.get(vendor)
        with self._lock:
            live_fps = plugin.probe_session_fingerprints()
            if live_fps is None:
                self.reindex([vendor])
                return 1
            outcome = self._reconcile_vendor(plugin, live_fps, publish=True)
            return outcome.upserted + len(outcome.recycled)

    def sync_session(self, vendor: str, session_id: str) -> bool:
        """Incremental single-session sync (triggered by a per-session file change)."""
        plugin = self._registry.get(vendor)
        with self._lock:
            fp = plugin.probe_session_fingerprint(session_id)
            if fp:
                known_fps, _ = self._db.get_known_fingerprints(vendor)
                if known_fps.get(session_id) == fp:
                    return False
            sess = plugin.load_session(session_id)
            if sess is not None and sess.event_count > 0:
                eff_fp = fp if sess.id == session_id else plugin.probe_session_fingerprint(sess.id)
                changed = self._upsert_one(plugin, sess, eff_fp, publish=True)
                if eff_fp:
                    self._db.save_known_fingerprints(vendor, [(sess.id, eff_fp, False)])
                return changed

            if fp:
                self._db.save_known_fingerprints(vendor, [(session_id, fp, True)])
            recycled = self._db.recycle_single_session(vendor, session_id)
            if recycled is None:
                return False
            log_event(
                _logger,
                logging.INFO,
                f"检测到源端会话已删除，自动移入回收站: {vendor}:{session_id[:12]}",
                event="realtime.session_recycled",
                vendor=vendor,
                context={"session_id": session_id},
            )
            self._publish_recycled(vendor, recycled)
            return True

    def ingest_loaded(self, plugin: VendorPlugin, session_id: str, *, publish: bool = True) -> IRSessionSummary | None:
        """Read one session straight from the vendor and upsert it (used after a migration write)."""
        loaded = plugin.load_session(session_id)
        if loaded is None:
            return None
        summary, _ = self._db.upsert_session(loaded, source_fingerprint=plugin.probe_session_fingerprint(loaded.id))
        if publish:
            self._publish_upserted(plugin.vendor, loaded, summary)
        return summary

    # ------------------------------------------------------------------ queries

    def search(
        self,
        *,
        vendor: str | None = None,
        project: str | None = None,
        search: str | None = None,
        include_subagents: bool = False,
        scope: str = "active",
    ) -> list[IRSessionSummary]:
        return self._db.query_sessions(
            vendor=vendor,
            project=project,
            search=search,
            include_subagents=include_subagents,
            scope=scope,
        )

    def get_session(self, vendor: str, session_id: str, *, refresh: bool = False) -> IRSession | None:
        if not refresh:
            cached = self._db.get_cached_session(vendor, session_id)
            if cached:
                return cached
        plugin = self._registry.get(vendor)
        fresh = plugin.load_session(session_id)
        if fresh:
            self._db.upsert_session(fresh, source_fingerprint=plugin.probe_session_fingerprint(fresh.id))
            return fresh
        # Source deleted in the vendor client: fall back to the Recycle Bin snapshot
        return self._db.get_cached_session(vendor, session_id)

    def recycle_bin_count(self) -> int:
        return self._db.count_recycle_bin_sessions()

    def overview_aggregates(self) -> dict[str, Any]:
        return self._db.get_session_overview_aggregates()

    # ------------------------------------------------------------------ recycle bin mutations

    def purge_session(self, vendor: str, session_id: str) -> dict[str, int]:
        self._registry.get(vendor)
        with self._mutations.run("session.purged", vendors=[vendor], context={"session_id": session_id}) as m:
            stats = self._db.purge_session(vendor, session_id)
            m.ok = stats.get("purged_sessions", 0) > 0
            m.context.update(stats)
            m.message = (
                f"彻底删除会话快照: {vendor}:{session_id[:12]} (回收无引用图片 {stats['reclaimed_media_assets']} 张)"
            )
            m.emit("session.purged", {"vendor": vendor, "session_id": session_id})
        return stats

    def empty_recycle_bin(self, vendor: str | None = None) -> dict[str, int]:
        if vendor:
            self._registry.get(vendor)
        with self._mutations.run("session.recycle_bin_emptied", vendors=[vendor] if vendor else []) as m:
            stats = self._db.empty_recycle_bin(vendor=vendor)
            m.ok = stats.get("purged_sessions", 0) > 0
            m.level = logging.INFO
            m.context.update(stats)
            m.message = (
                f"清空会话回收站: 彻底移除 {stats['purged_sessions']} 条已删快照，"
                f"回收无引用图片 {stats['reclaimed_media_assets']} 张"
            )
            m.emit(
                "recycle_bin.emptied",
                {"vendor": vendor or "all", "purged_sessions": stats["purged_sessions"]},
            )
        return stats
