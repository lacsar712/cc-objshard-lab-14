# -*- coding: utf-8 -*-
"""正式完整性报告在册锁。

ETag 链核验账册里一旦有会话的正式（定档）完整性报告且未撤回，该会话
就处于“正式报告在册”态：分片会话主行不得回退为试会话（草稿），下游
合并完成记录也不得退回试写态。三处（账册 / 会话 / 合并进度）共用本模块
计算锁定原因，保证标记互斥、账实一致。
"""
from __future__ import annotations

from typing import Any

from db import connect

# 已定档（正式）的完整性报告状态：核验通过之后的正向状态。
FORMAL_STATUSES = frozenset(
    {
        "已核对",
        "待合并",
        "已合并",
        "已完成",
        "已签发",
        "待出站",
        "策略生效",
        "观察中",
    }
)

# 试会话 / 试写态：回退只能退到这里，也正因如此需要被正式报告锁死。
TRIAL_STATUSES = frozenset({"草稿"})

# 依规撤回作废的状态：报告退出正式态后，上游才允许降回试会话。
WITHDRAWN_STATUSES = frozenset({"已过期", "已中止"})

FORMAL_MARK = "正式完整性报告在册"
TRIAL_MARK = "试会话"
CONFLICT_MARK = "状态冲突"
NORMAL_MARK = "常规"

LOCK_REASON = "正式完整性报告 {report} 在册未撤回（状态：{status}），锁定上游回退试会话"
CONFLICT_REASON = "正式完整性报告 {report} 在册，但{screen}已退回试会话/试写态「草稿」，账实冲突，拒绝推进"
REPORT_ON_TRIAL_REASON = "分片会话 {session} 处于试会话「草稿」，禁止并写正式完整性报告标记"
MERGE_TRIAL_REASON = "链 {chain} 下的合并记录仍处试写态「草稿」，禁止并写正式完整性报告标记"


def is_formal(status: Any) -> bool:
    return str(status or "") in FORMAL_STATUSES


def is_trial(status: Any) -> bool:
    return str(status or "") in TRIAL_STATUSES


def is_withdrawn(status: Any) -> bool:
    return str(status or "") in WITHDRAWN_STATUSES


class LockedError(ValueError):
    """回写被正式完整性报告锁定。"""

    def __init__(
        self,
        message: str,
        *,
        lock_reason: str = "",
        code: str = "FORMAL_REPORT_LOCK",
        report_no: str = "",
    ) -> None:
        super().__init__(message)
        self.lock_reason = lock_reason or message
        self.code = code
        self.report_no = report_no


def lock_reason_for(report_no: Any, status: Any) -> str:
    return LOCK_REASON.format(report=report_no or "-", status=status or "-")


def _rows_for_session(conn, session_no: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT chain_no, session_no, status, part_count, composite_etag FROM etag_chain WHERE session_no=? ORDER BY id",
        (str(session_no or ""),),
    ).fetchall()
    return [dict(row) for row in rows if is_formal(row["status"])]


def formal_lock(session_no: str, conn=None) -> dict[str, Any]:
    """返回某会话当前的正式报告锁定态。"""
    owned = conn is None
    if owned:
        conn = connect()
    try:
        reports = _rows_for_session(conn, session_no)
    finally:
        if owned:
            conn.close()
    if not reports:
        return {
            "locked": False,
            "report_no": "",
            "report_status": "",
            "reports": [],
            "lock_reason": "",
        }
    report = reports[0]
    return {
        "locked": True,
        "report_no": str(report.get("chain_no") or ""),
        "report_status": str(report.get("status") or ""),
        "reports": reports,
        "lock_reason": lock_reason_for(report.get("chain_no"), report.get("status")),
    }


def formal_map(conn) -> dict[str, list[dict[str, Any]]]:
    """会话号 -> 在册正式报告列表（批量，避免 N+1）。"""
    rows = conn.execute(
        "SELECT chain_no, session_no, status, part_count, composite_etag FROM etag_chain ORDER BY id"
    ).fetchall()
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if is_formal(row["status"]):
            out.setdefault(str(row["session_no"] or ""), []).append(dict(row))
    return out


def chain_session_map(conn) -> dict[str, str]:
    rows = conn.execute("SELECT chain_no, session_no FROM etag_chain ORDER BY id").fetchall()
    return {str(row["chain_no"] or ""): str(row["session_no"] or "") for row in rows}


def merge_map(conn) -> dict[str, list[dict[str, Any]]]:
    """会话号 -> 合并完成记录列表（跨页核验用）。"""
    rows = conn.execute(
        "SELECT m.merge_no, m.status, m.chain_no, e.session_no "
        "FROM merge_complete m LEFT JOIN etag_chain e ON e.chain_no=m.chain_no ORDER BY m.id"
    ).fetchall()
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(str(row["session_no"] or ""), []).append(
            {"merge_no": row["merge_no"], "status": row["status"], "chain_no": row["chain_no"]}
        )
    return out


def session_status_map(conn, session_no: str | None = None) -> dict[str, str]:
    if session_no is None:
        rows = conn.execute("SELECT session_no, status FROM shard_session ORDER BY id").fetchall()
    else:
        rows = conn.execute(
            "SELECT session_no, status FROM shard_session WHERE session_no=? ORDER BY id DESC LIMIT 1",
            (str(session_no),),
        ).fetchall()
    return {str(row["session_no"] or ""): str(row["status"] or "") for row in rows}


def _apply_common(item: dict[str, Any], locked: bool, report: dict[str, Any] | None, trial: bool, screen: str) -> None:
    item["formal_report"] = bool(locked)
    item["formal_report_no"] = str((report or {}).get("chain_no") or "")
    item["formal_report_status"] = str((report or {}).get("status") or "")
    item["locked"] = bool(locked)
    item["conflict"] = bool(locked and trial)
    # 正式报告标记与试会话/试写标记严格互斥：正式报告在册时 trial 必为 False。
    item["trial"] = bool(trial and not locked)
    item["can_rollback_trial"] = not locked
    if item["conflict"]:
        item["state"] = CONFLICT_MARK
        item["lock_reason"] = CONFLICT_REASON.format(
            report=item["formal_report_no"] or "-", screen=screen
        )
    elif locked:
        item["state"] = FORMAL_MARK
        item["lock_reason"] = lock_reason_for(item["formal_report_no"], item["formal_report_status"])
    else:
        item["state"] = TRIAL_MARK if trial else NORMAL_MARK
        item["lock_reason"] = ""
    item["lock_reason_zh"] = item["lock_reason"]


def annotate_session(
    row: dict[str, Any],
    formal_reports: dict[str, list[dict[str, Any]]],
    merges: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    item = dict(row)
    session_no = str(item.get("session_no") or "")
    reports = formal_reports.get(session_no) or []
    report = reports[0] if reports else None
    _apply_common(item, bool(reports), report, is_trial(item.get("status")), "分片会话主行")
    records = (merges or {}).get(session_no) or []
    item["merge_records"] = records
    item["merge_status"] = ",".join(str(rec.get("status") or "") for rec in records)
    if report and records:
        item["cross_state"] = (
            item["state"]
            + " · 合并 "
            + ",".join(str(rec.get("merge_no") or "") + ":" + str(rec.get("status") or "") for rec in records)
        )
    else:
        item["cross_state"] = item["state"]
    return item


def annotate_chain(row: dict[str, Any], session_statuses: dict[str, str] | None = None) -> dict[str, Any]:
    item = dict(row)
    session_no = str(item.get("session_no") or "")
    formal = is_formal(item.get("status"))
    session_status = (session_statuses or {}).get(session_no)
    _apply_common(item, formal, item if formal else None, is_trial(session_status), "分片会话主行")
    if formal and is_trial(session_status):
        item["lock_reason"] = CONFLICT_REASON.format(
            report=item.get("chain_no") or "-", screen="分片会话主行"
        )
        item["lock_reason_zh"] = item["lock_reason"]
    return item


def annotate_merge(
    row: dict[str, Any],
    chain_sessions: dict[str, str],
    formal_reports: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    item = dict(row)
    session_no = chain_sessions.get(str(item.get("chain_no") or ""), "")
    reports = formal_reports.get(session_no) or []
    report = reports[0] if reports else None
    item["session_no"] = session_no
    _apply_common(item, bool(reports), report, is_trial(item.get("status")), "合并完成记录")
    return item


def ensure_no_trial_rollback(session_no: Any, target_status: Any, screen: str, conn=None) -> None:
    """目标状态是试会话/试写态且上游正式报告在册时，拒绝回写。"""
    if not is_trial(target_status):
        return
    lock = formal_lock(str(session_no or ""), conn=conn)
    if lock["locked"]:
        raise LockedError(
            lock["lock_reason"],
            lock_reason=lock["lock_reason"],
            report_no=lock["report_no"],
        )


def ensure_formal_report_allowed(session_no: Any, chain_no: Any, conn=None) -> None:
    """禁止把正式报告标记并写到仍处试会话/试写态的上游。"""
    owned = conn is None
    if owned:
        conn = connect()
    try:
        statuses = session_status_map(conn, str(session_no or ""))
        session_status = statuses.get(str(session_no or ""))
        if is_trial(session_status):
            reason = REPORT_ON_TRIAL_REASON.format(session=str(session_no or "-"))
            raise LockedError(reason, lock_reason=reason, code="TRIAL_STATE_CONFLICT")
        if chain_no:
            merges = conn.execute(
                "SELECT status FROM merge_complete WHERE chain_no=?", (str(chain_no),)
            ).fetchall()
            if any(is_trial(row["status"]) for row in merges):
                reason = MERGE_TRIAL_REASON.format(chain=str(chain_no))
                raise LockedError(reason, lock_reason=reason, code="TRIAL_STATE_CONFLICT")
    finally:
        if owned:
            conn.close()


def reconcile() -> dict[str, Any]:
    """账实对账：正式报告仍生效时，上游会话或合并进度是否被退回试态。

    返回三处（账册 / 会话 / 合并）一致的锁定视图，供各页同步挂出原因。
    """
    with connect() as conn:
        chains = chain_session_map(conn)
        reports = formal_map(conn)
        statuses = session_status_map(conn)
        merges = merge_map(conn)
        merge_rows = conn.execute(
            "SELECT merge_no, chain_no, status FROM merge_complete ORDER BY id"
        ).fetchall()

    conflicts: list[dict[str, Any]] = []
    locked_sessions: list[dict[str, Any]] = []

    for session_no, items in sorted(reports.items()):
        report = items[0]
        status = statuses.get(session_no)
        locked_sessions.append(
            {
                "session_no": session_no,
                "report_no": str(report.get("chain_no") or ""),
                "report_status": str(report.get("status") or ""),
                "session_status": status,
                "locked": True,
                "can_rollback_trial": False,
                "merge_no": "",
                "merge_status": "",
            }
        )
        if is_trial(status):
            conflicts.append(
                {
                    "kind": CONFLICT_MARK,
                    "ref": session_no,
                    "report_no": str(report.get("chain_no") or ""),
                    "text": CONFLICT_REASON.format(
                        report=report.get("chain_no") or "-", screen="分片会话主行"
                    ),
                    "lock_reason": CONFLICT_REASON.format(
                        report=report.get("chain_no") or "-", screen="分片会话主行"
                    ),
                    "blocked": True,
                }
            )

    for row in merge_rows:
        merge_no = str(row["merge_no"] or "")
        chain_no = str(row["chain_no"] or "")
        session_no = chains.get(chain_no, "")
        report = (reports.get(session_no) or [None])[0]
        if not report:
            continue
        if is_trial(row["status"]):
            reasons = CONFLICT_REASON.format(
                report=report.get("chain_no") or "-", screen="合并完成记录"
            )
            conflicts.append(
                {
                    "kind": CONFLICT_MARK,
                    "ref": merge_no,
                    "report_no": str(report.get("chain_no") or ""),
                    "text": reasons,
                    "lock_reason": reasons,
                    "blocked": True,
                }
            )
        for entry in locked_sessions:
            if entry["session_no"] == session_no:
                entry["merge_no"] = merge_no
                entry["merge_status"] = str(row["status"] or "")
                break

    return {
        "formal_statuses": sorted(FORMAL_STATUSES),
        "trial_statuses": sorted(TRIAL_STATUSES),
        "withdrawn_statuses": sorted(WITHDRAWN_STATUSES),
        "locked_count": len(locked_sessions),
        "conflict_count": len(conflicts),
        "locked_sessions": locked_sessions,
        "conflicts": conflicts,
        "ok": not conflicts,
        "summary_zh": (
            "正式完整性报告在册，上游回退试会话/试写态一律拒绝"
            if locked_sessions
            else "暂无在册正式完整性报告"
        ),
    }


def annotate_snapshot_pages(pages: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """联读快照三处同步挂出正式报告锁定原因。"""
    with connect() as conn:
        chains = chain_session_map(conn)
        reports = formal_map(conn)
        statuses = session_status_map(conn)
        merges = merge_map(conn)
    out = dict(pages)
    out["sessions"] = [annotate_session(dict(r), reports, merges) for r in pages.get("sessions") or []]
    out["etags"] = [annotate_chain(dict(r), statuses) for r in pages.get("etags") or []]
    out["completes"] = [annotate_merge(dict(r), chains, reports) for r in pages.get("completes") or []]
    return out
