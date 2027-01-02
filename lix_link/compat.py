"""Lix Link 2.0 适配层（B1-B3，SPEC §9）。

1.0 的 node.py / store.py / protocol.py / executor.py / daemon.py / config.py 一行不改；
本模块仅装配能力协商（auth.hello/auth.ok payload 可选 capabilities）、
断线续查与 (task_id, seq) 去重、多端扇出与冲突并列汇总。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import uuid
from typing import Any, Callable, Dict, List, Optional

from lix_core.orchestration.link_gateway import (
    CAP_BATCH_FANOUT, CAP_RECONNECT_RESUME, CapabilityNegotiation,
    FanoutReport, ResumeReport, TERMINAL_STATES,
)


class LinkGatewayAdapter:
    """实现 lix_core.orchestration.LinkGateway 协议的 1.0 兼容适配器。

    所有外部 IO 均可注入（node 或 submitter/status_fn/events_fn/tasks_fn），
    便于在 mock 模式下做断网、重投、冲突的确定性测试（AC-11）。
    """

    def __init__(self, node=None, *, submitter: Optional[Callable] = None,
                 status_fn: Optional[Callable] = None,
                 events_fn: Optional[Callable] = None,
                 tasks_fn: Optional[Callable] = None,
                 event_log=None,
                 local_caps: Optional[CapabilityNegotiation] = None):
        self.node = node
        self._submitter = submitter
        self._status_fn = status_fn or (node.get_task_status if node else None)
        self._events_fn = events_fn or (node.get_events if node else None)
        self._tasks_fn = tasks_fn or (node.list_tasks if node else None)
        self.event_log = event_log
        self.local_caps = local_caps or CapabilityNegotiation(
            protocol_ext=[CAP_BATCH_FANOUT, CAP_RECONNECT_RESUME], max_fanout=4)
        self.peer_caps: Dict[str, CapabilityNegotiation] = {}
        self._seen_events: set = set()      # (task_id, seq)
        self._seen_results: set = set()     # result_id 幂等去重

    # ── B1 能力协商（加法字段）────────────────────────────────────────────
    def hello_payload(self, peer_payload: Optional[dict] = None) -> dict:
        """生成 auth.hello/auth.ok payload 的 capabilities 加法字段。

        1.0 解析器对未知 payload 键忽略不报 INVALID_MESSAGE（G1 LK-08 已定向验证）。
        """
        peer = CapabilityNegotiation.from_payload(peer_payload)
        negotiated = self.local_caps.negotiate(peer)
        return negotiated.to_payload()

    def note_peer(self, device: str, payload: Optional[dict]) -> CapabilityNegotiation:
        peer = CapabilityNegotiation.from_payload(payload)
        self.peer_caps[device] = self.local_caps.negotiate(peer)
        return self.peer_caps[device]

    def _caps_for(self, device: str) -> CapabilityNegotiation:
        # 未协商的端点按 1.0 现行为（无扩展交集）
        return self.peer_caps.get(device) or CapabilityNegotiation(protocol_ext=[], max_fanout=0)

    def _submit(self, **kwargs) -> dict:
        fn = self._submitter or (lambda **kw: self.node.submit_task(**kw))
        res = fn(**kwargs)
        if not asyncio.iscoroutine(res):
            return res
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(res)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(lambda: asyncio.run(res)).result()

    # ── B3 多端扇出 ───────────────────────────────────────────────────────
    def submit_fanout(self, targets: List[str], prompt: str,
                      files: Optional[List[str]] = None,
                      timeout_sec: int = 300,
                      metadata: Optional[Dict[str, Any]] = None,
                      peer_caps: Optional[Dict[str, dict]] = None) -> FanoutReport:
        """一次提交向多目标派发；不支持 batch.fanout/1 时退化为逐端串行后本地汇总。"""
        targets = list(targets or [])
        if peer_caps:
            for dev, payload in peer_caps.items():
                self.note_peer(dev, payload)
        root_id = str(uuid.uuid4())
        supported = bool(targets) and all(
            self._caps_for(t).supports(CAP_BATCH_FANOUT) for t in targets)
        limit = min([self._caps_for(t).max_fanout for t in targets] or [4])
        if limit > 0:
            targets = targets[:limit]
        meta = dict(metadata or {})
        meta.setdefault("capabilities", self.local_caps.to_payload()["capabilities"])
        kwargs = dict(prompt=prompt, files=files, wait=False, timeout_sec=timeout_sec,
                      root_task_id=root_id, metadata=meta)

        per_target: List[Dict[str, Any]] = []
        if supported:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(targets)))) as ex:
                futs = {ex.submit(self._submit, target=t, **kwargs): t for t in targets}
                for fut in concurrent.futures.as_completed(futs):
                    t = futs[fut]
                    try:
                        per_target.append(self._normalize_target(t, fut.result()))
                    except Exception as e:
                        per_target.append(self._normalize_target(t, {"status": "REJECTED",
                                                                     "error": str(e)[:160]}))
        else:
            for t in targets:
                try:
                    per_target.append(self._normalize_target(t, self._submit(target=t, **kwargs)))
                except Exception as e:
                    per_target.append(self._normalize_target(t, {"status": "REJECTED",
                                                                 "error": str(e)[:160]}))
        per_target.sort(key=lambda r: targets.index(r["device"]))
        conflicts = self._find_conflicts(per_target)
        report = FanoutReport(root_task_id=root_id, per_target=per_target,
                              unresolved_conflicts=conflicts,
                              degraded_to_serial=not supported)
        self._emit({"event": "link_fanout", "root_task_id": root_id,
                    "degraded_to_serial": not supported,
                    "targets": [r["device"] for r in per_target],
                    "conflicts": len(conflicts)})
        return report

    @staticmethod
    def _normalize_target(device: str, res: dict) -> dict:
        res = res or {}
        summary = res.get("summary") or res.get("error") or ""
        output = res.get("output") or res.get("output_tail") or ""
        return {
            "device": device,
            "task_id": res.get("task_id") or "",
            "status": res.get("status") or res.get("code") or "UNKNOWN",
            "summary": str(summary)[:200],
            "output_tail": str(output)[-300:],
            "error_code": res.get("error_code"),
        }

    @staticmethod
    def _find_conflicts(per_target: List[dict]) -> List[dict]:
        """成功结论不一致时并列列出，标注来源设备，禁止静默取其一。"""
        done = [r for r in per_target if r["status"] == "SUCCEEDED" and r["summary"]]
        values = {r["summary"] for r in done}
        if len(done) < 2 or len(values) <= 1:
            return []
        return [{"summary": r["summary"], "source_device": r["device"],
                 "task_id": r["task_id"]} for r in done]

    # ── B2 断线续查与去重 ─────────────────────────────────────────────────
    def resume_pending(self, root_task_id: str) -> ResumeReport:
        """按 root_task_id 恢复 pending 视图与事件去重；终态任务绝不重新执行。"""
        report = ResumeReport(root_task_id=root_task_id)
        if self._tasks_fn is None:
            return report
        tasks = [t for t in (self._tasks_fn() or [])
                 if t.get("root_task_id") == root_task_id]
        for t in tasks:
            tid = t.get("task_id")
            if not tid:
                continue
            status = t.get("status") or t.get("state")
            if status in TERMINAL_STATES:
                report.unchanged_terminal += 1
                continue
            fresh = self._status_fn(tid) if self._status_fn else None
            if isinstance(fresh, dict):
                report.restored_tasks.append({
                    "task_id": tid,
                    "status": fresh.get("status") or fresh.get("state") or status,
                    "summary": fresh.get("summary"),
                })
            else:
                report.restored_tasks.append({"task_id": tid, "status": status})
            self._collect_events(tid, report)
        self._emit({"event": "link_resume", "root_task_id": root_task_id,
                    "restored": len(report.restored_tasks),
                    "skipped_duplicates": report.skipped_duplicates,
                    "unchanged_terminal": report.unchanged_terminal})
        return report

    def _collect_events(self, task_id: str, report: ResumeReport) -> None:
        if self._events_fn is None:
            return
        for ev in (self._events_fn(task_id, 0) or []):
            seq = ev.get("seq")
            key = (task_id, seq)
            if key in self._seen_events:
                report.skipped_duplicates += 1
                continue
            self._seen_events.add(key)
            report.replayed_events.append(dict(ev))

    # ── 幂等结果去重（at-least-once 重投）─────────────────────────────────
    def record_result(self, result_id: str, task_id: str, payload: Optional[dict] = None) -> bool:
        """首次结果返回 True；重复 result_id 返回 False（idempotency_key 透传不改）。"""
        if not result_id or result_id in self._seen_results:
            return False
        self._seen_results.add(result_id)
        self._emit({"event": "link_result", "result_id": result_id,
                    "task_id": task_id, "summary": (payload or {}).get("summary")})
        return True

    def _emit(self, payload: dict) -> None:
        if self.event_log is not None:
            self.event_log.emit("team_event", payload)
