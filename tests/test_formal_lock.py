# -*- coding: utf-8 -*-
"""正式完整性报告在册锁：会话 / 合并 / 账册三处账实一致，禁回退试态。"""
import threading

import pytest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OBJSHARD_DATA", str(tmp_path / "lock"))
    from http_core import boot, handle

    boot()
    status, _body, _ctype, cookie, *_rest = handle(
        "POST", "/api/login", {"username": "admin", "password": "admin123"}, {}, {}
    )
    assert status == 200
    token = cookie[1]
    yield handle, {"objshard_session": token}


def _get(handle, cookies, path):
    import json

    status, body, _ctype, *_rest = handle("GET", path, None, cookies, {})
    return status, json.loads(body)


def _post(handle, cookies, path, payload):
    import json

    status, body, _ctype, *_rest = handle("POST", path, payload, cookies, {})
    return status, json.loads(body)


def _seed_ledger(handle, cookies):
    snap = _get(handle, cookies, "/api/gate/snapshot")[1]
    ledger = snap["formal_report"]
    assert ledger["locked_count"] >= 1
    locked = {row["session_no"]: row for row in ledger["locked_sessions"]}
    assert "SES-OK" in locked
    assert locked["SES-OK"]["report_no"] == "ET-OK"
    assert locked["SES-OK"]["can_rollback_trial"] is False
    return snap, locked


def test_fail_a_formal_report_blocks_session_rollback(env):
    """失败测甲：正式报告生效时，分片会话主行不得被降级改写为试会话。"""
    handle, cookies = env
    snap, _locked = _seed_ledger(handle, cookies)
    sessions = snap["pages"]["sessions"]
    target = next(row for row in sessions if row["session_no"] == "SES-OK")
    assert target["formal_report"] is True
    assert target["locked"] is True
    # 正式报告标记与试会话标记互斥：不得同时为真。
    assert not (target["formal_report"] and target["trial"])
    assert target["state"] == "正式完整性报告在册"
    assert "ET-OK" in target["lock_reason"]

    status, payload = _post(handle, cookies, "/api/sessions/1/status", {"status": "草稿"})
    assert status == 423
    assert payload["code"] == "FORMAL_REPORT_LOCK"
    assert "ET-OK" in payload["lock_reason"]

    after = _get(handle, cookies, "/api/sessions")[1]["items"]
    row = next(item for item in after if item["session_no"] == "SES-OK")
    assert row["status"] != "草稿"
    assert row["can_rollback_trial"] is False


def test_fail_b_completes_not_marked_rewritable(env):
    """失败测乙：合并进度页不得把违规回退的记录误标成可回写齐套。"""
    handle, cookies = env
    snap, _locked = _seed_ledger(handle, cookies)
    merge = snap["pages"]["completes"][0]
    assert merge["merge_no"] == "MRG-OK"
    assert merge["locked"] is True
    assert merge["formal_report"] is True
    assert merge["can_rollback_trial"] is False
    assert merge["state"] == "正式完整性报告在册"
    assert "ET-OK" in merge["lock_reason"]

    status, payload = _post(handle, cookies, "/api/completes/1/status", {"status": "草稿"})
    assert status == 423
    assert payload["code"] == "FORMAL_REPORT_LOCK"

    after = _get(handle, cookies, "/api/completes")[1]["items"]
    row = next(item for item in after if item["merge_no"] == "MRG-OK")
    assert row["status"] != "草稿"
    assert row["can_rollback_trial"] is False


def test_reconcile_flags_shadow_trial_changes(env):
    """正式报告存续下的影子试会话改动须被三处对账识破，不得假绿。"""
    handle, cookies = env
    import db

    with db.connect() as conn:
        conn.execute("UPDATE shard_session SET status='草稿' WHERE session_no='SES-OK'")
        conn.execute("UPDATE merge_complete SET status='草稿' WHERE merge_no='MRG-OK'")
        conn.commit()

    snap = _get(handle, cookies, "/api/gate/snapshot")[1]
    ledger = snap["formal_report"]
    assert ledger["ok"] is False
    refs = {item["ref"] for item in ledger["conflicts"]}
    assert {"SES-OK", "MRG-OK"} <= refs

    sess = next(r for r in snap["pages"]["sessions"] if r["session_no"] == "SES-OK")
    comp = next(r for r in snap["pages"]["completes"] if r["merge_no"] == "MRG-OK")
    etag = next(r for r in snap["pages"]["etags"] if r["chain_no"] == "ET-OK")
    assert sess["conflict"] is True and sess["state"] == "状态冲突"
    assert comp["conflict"] is True and comp["state"] == "状态冲突"
    # 三处同步挂出正式报告在册的锁定原因。
    for row in (sess, comp, etag):
        assert row["locked"] is True
        assert "ET-OK" in row["lock_reason"]
    # 冲突状态同时回灌到阻断队列。
    triage = _get(handle, cookies, "/api/gate/triage")[1]
    assert any(item["kind"] == "账实冲突" for item in triage["items"])


def test_withdrawn_report_allows_rollback(env):
    """正式报告依规撤回作废后，上游才允许降回试会话。"""
    handle, cookies = env
    status, _payload = _post(handle, cookies, "/api/etags/1/status", {"status": "已中止"})
    assert status == 200

    snap = _get(handle, cookies, "/api/gate/snapshot")[1]
    assert all(row["session_no"] != "SES-OK" for row in snap["formal_report"]["locked_sessions"])
    sess = next(r for r in snap["pages"]["sessions"] if r["session_no"] == "SES-OK")
    assert sess["locked"] is False and sess["can_rollback_trial"] is True

    status, payload = _post(handle, cookies, "/api/sessions/1/status", {"status": "草稿"})
    assert status == 200
    assert payload["item"]["status"] == "草稿"


def test_concurrent_rollback_is_serialized(env):
    """争用失败测：两路并发把 SES-OK 改回试会话，须被串行锁全部拒绝，无双写。"""
    handle, cookies = env
    results: list[tuple[int, dict]] = []
    lock = threading.Lock()

    def worker():
        status, payload = _post(handle, cookies, "/api/sessions/1/status", {"status": "草稿"})
        with lock:
            results.append((status, payload))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 2
    assert all(status == 423 for status, _payload in results)
    assert all(payload.get("code") == "FORMAL_REPORT_LOCK" for _status, payload in results)

    rows = _get(handle, cookies, "/api/sessions")[1]["items"]
    row = next(item for item in rows if item["session_no"] == "SES-OK")
    assert row["status"] != "草稿"
    # 账册与会话表账实对应：正式报告仍在册，会话未退试态。
    snap = _get(handle, cookies, "/api/gate/snapshot")[1]
    assert snap["formal_report"]["ok"] is True
    assert snap["formal_report"]["locked_count"] >= 1


def test_shadow_trial_writes_refused(env):
    """正式报告在册时，新建试会话/试写合并影子行同样被拒。"""
    handle, cookies = env
    status, payload = _post(
        handle,
        cookies,
        "/api/sessions",
        {
            "session_no": "SES-OK",
            "bucket_code": "BKT-HOT",
            "object_key": "reports/2026/shadow.bin",
            "part_size": 8,
            "declared_parts": 2,
            "status": "草稿",
        },
    )
    assert status == 423
    assert payload["code"] == "FORMAL_REPORT_LOCK"

    status, payload = _post(
        handle,
        cookies,
        "/api/completes",
        {
            "merge_no": "MRG-SHADOW",
            "chain_no": "ET-OK",
            "object_etag": "abc-2",
            "merged_bytes": 40,
            "status": "草稿",
        },
    )
    assert status == 423
    assert payload["code"] == "FORMAL_REPORT_LOCK"


def test_formal_mark_cannot_join_trial_session(env):
    """正式报告标记与试会话/试写标记严禁并写。"""
    handle, cookies = env
    # 先把会话降为试会话（须先撤回正式报告才允许）。
    assert _post(handle, cookies, "/api/etags/1/status", {"status": "已中止"})[0] == 200
    assert _post(handle, cookies, "/api/sessions/1/status", {"status": "草稿"})[0] == 200

    status, payload = _post(
        handle,
        cookies,
        "/api/etags",
        {"chain_no": "ET-NEW", "session_no": "SES-OK", "part_count": 2, "composite_etag": "abc-2", "status": "已核对"},
    )
    assert status == 423
    assert payload["code"] == "TRIAL_STATE_CONFLICT"

    # 已是正式报告的行不得直接改回试态并写混乱（会话仍试态时）
    status, payload = _post(
        handle,
        cookies,
        "/api/etags/1/status",
        {"status": "已核对"},
    )
    assert status == 423
    assert payload["code"] == "TRIAL_STATE_CONFLICT"


def test_formal_report_cannot_be_silently_demoted(env):
    """正式报告不得直接抹回试写态，须先依规撤回作废。"""
    handle, cookies = env
    status, payload = _post(handle, cookies, "/api/etags/1/status", {"status": "草稿"})
    assert status == 423
    assert payload["code"] == "WITHDRAWAL_REQUIRED"
    row = next(r for r in _get(handle, cookies, "/api/etags")[1]["items"] if r["chain_no"] == "ET-OK")
    assert row["status"] == "已核对"
    assert row["locked"] is True
