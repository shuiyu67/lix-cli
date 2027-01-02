"""并发工具执行器（A1，SPEC §5）。

三阶段：pre-flight 安全审查（主线程串行）→ 分组并发执行（read 并发 / write+exec 串行）
→ 按下标回填。媒体采集按调用隔离（§5.4），worker 内禁止写历史（§5.7）。
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from typing import Callable, Dict, List, Optional

from .contracts import (BatchCancelToken, BatchResult, ToolCallSpec,
                        ToolInvocationContext, ToolOutcome)
from .event_log import EventLog
from ..multimodal import current_caps, current_cap_sources, current_protocol

logger = logging.getLogger(__name__)


class ConcurrentToolRunner:
    """主线程调用。cli 提供 _execute_tool_by_name(safety_prechecked=True) 执行体。"""

    def __init__(self, cli, budget_deadline_fn: Callable[[], float],
                 event_log: EventLog, max_read_workers: int = 4):
        self.cli = cli
        self._deadline_fn = budget_deadline_fn
        self.event_log = event_log
        self.max_read_workers = max_read_workers

    # ── 执行入口 ────────────────────────────────────────────────────────
    def execute_batch(self, specs: List[ToolCallSpec],
                      cancel_token: Optional[BatchCancelToken] = None) -> BatchResult:
        cancel_token = cancel_token or BatchCancelToken()
        t0 = time.monotonic()
        outcomes: Dict[int, ToolOutcome] = {}

        # ── 阶段 1：pre-flight 安全审查（主线程串行）─────────────────────
        for spec in specs:
            if cancel_token.cancelled:
                outcomes[spec.index] = ToolOutcome(index=spec.index, call_id=spec.call_id,
                                                   ok=False, cancelled=True,
                                                   error_code="cancelled")
                continue
            from ..safety import get_safety
            allowed, msg = get_safety().check(spec.tool_name, spec.arguments)
            if not allowed:
                outcomes[spec.index] = ToolOutcome(
                    index=spec.index, call_id=spec.call_id, ok=False,
                    result_text=f"操作被拒绝: {msg}", error_code="denied")
                self.event_log.emit("tool_end", {"call_id": spec.call_id, "denied": True})
                continue

        # ── 阶段 2：分组并发执行 ─────────────────────────────────────────
        # pre-flight 已处理的（denied / cancelled）已进入 outcomes，执行组只取未处理的
        pending = [s for s in specs if s.index not in outcomes]
        read_specs = [s for s in pending if s.tier == "read"]
        serial_specs = [s for s in pending if s.tier in ("write", "exec")]

        concurrency_used = 0
        if read_specs and not cancel_token.cancelled:
            workers = min(len(read_specs), self.max_read_workers)
            concurrency_used = workers
            futures = {}
            pool = ThreadPoolExecutor(max_workers=workers)
            try:
                for spec in read_specs:
                    if cancel_token.cancelled:
                        break
                    # caps/protocol 必须在主线程 context 取（ThreadPoolExecutor 不复制
                    # 主线程 context，§5.4），随后由 worker 内 bind_invocation 绑定。
                    ctx = ToolInvocationContext(
                        call_id=spec.call_id, caps=current_caps(),
                        protocol=current_protocol(),
                        cap_sources=current_cap_sources(),
                        deadline=self._deadline_fn(),
                        cancel_event=cancel_token.event)
                    self.event_log.emit("tool_start", {"call_id": spec.call_id,
                                                       "tool": spec.tool_name, "tier": "read"})
                    fut = pool.submit(self._run_one, spec, ctx)
                    futures[fut] = spec
                # 批级 deadline：超时后停止等待，在飞调用按 timeout 标记（§5.5 诚实限制，
                # 进程内工具无法安全杀死，不假装已终止），已完成项照常回填。
                batch_deadline = self._deadline_fn()
                while futures and not cancel_token.cancelled:
                    left = batch_deadline - time.monotonic()
                    # inf 超时在部分平台触发 OverflowError，用 None（无限等待）代替
                    wait_timeout = None if left == float("inf") else max(0.0, left)
                    done, _ = wait(list(futures), timeout=wait_timeout,
                                   return_when=FIRST_COMPLETED)
                    if not done:
                        break
                    for fut in done:
                        spec = futures.pop(fut)
                        outcome = self._finish_outcome(fut, spec)
                        outcomes[spec.index] = outcome
                if cancel_token.cancelled:
                    for fut in list(futures):
                        spec = futures.pop(fut)
                        try:
                            fut.cancel()
                        except Exception:
                            pass
                        outcomes[spec.index] = ToolOutcome(
                            index=spec.index, call_id=spec.call_id, ok=False,
                            cancelled=True, error_code="cancelled")
                else:
                    # 批级超时：在飞调用立即标记 timeout（§5.5 诚实限制：进程内工具无法
                    # 安全终止，不等待其结束、不取其结果，避免批被拖死、不假装完成）。
                    for fut, spec in futures.items():
                        try:
                            fut.cancel()
                        except Exception:
                            pass
                        outcomes[spec.index] = ToolOutcome(
                            index=spec.index, call_id=spec.call_id, ok=False,
                            timed_out=True, error_code="timeout",
                            result_text="工具调用超时，已标记并继续")
            finally:
                # 不等待在飞任务：避免批超时被在飞工具拖死（诚实：无法安全终止进程内工具）
                pool.shutdown(wait=False)

        # 阶段 2b：write/exec 串行（W1 默认）
        for spec in serial_specs:
            if cancel_token.cancelled:
                outcomes[spec.index] = ToolOutcome(
                    index=spec.index, call_id=spec.call_id, ok=False,
                    cancelled=True, error_code="cancelled")
                continue
            ctx = ToolInvocationContext(
                call_id=spec.call_id, caps=current_caps(),
                protocol=current_protocol(),
                cap_sources=current_cap_sources(),
                deadline=self._deadline_fn(),
                cancel_event=cancel_token.event)
            self.event_log.emit("tool_start", {"call_id": spec.call_id,
                                               "tool": spec.tool_name, "tier": spec.tier})
            outcome = self._run_one(spec, ctx)
            outcomes[spec.index] = outcome

        # ── 阶段 3：批次汇总 ─────────────────────────────────────────────
        wall_ms = int((time.monotonic() - t0) * 1000)
        self.event_log.emit("batch_summary", {
            "batch_wall_ms": wall_ms,
            "concurrency_used": concurrency_used,
            "count": len(specs),
        })
        return BatchResult(outcomes=outcomes, batch_wall_ms=wall_ms,
                           concurrency_used=concurrency_used)

    # ── worker 模板（§5.4 媒体隔离）────────────────────────────────────
    def _run_one(self, spec: ToolCallSpec, ctx: ToolInvocationContext) -> ToolOutcome:
        from ..multimodal import bind_invocation, end_invocation
        tok = bind_invocation(ctx)
        t0 = time.monotonic()
        try:
            if ctx.cancel_event.is_set():
                return ToolOutcome(index=spec.index, call_id=spec.call_id, ok=False,
                                   cancelled=True, error_code="cancelled",
                                   duration_ms=int((time.monotonic() - t0) * 1000))
            result = self.cli._execute_tool_by_name(
                spec.tool_name, spec.arguments, safety_prechecked=True)
            from ..multimodal import take_pending_media
            media = take_pending_media()
            is_err = bool(getattr(self.cli, "_is_tool_error", lambda r: False)(result))
            outcome = ToolOutcome(
                index=spec.index, call_id=spec.call_id, ok=not is_err,
                result_text=result if result else "执行完成",
                media_parts=media,
                error_code="upstream_error" if is_err else None,
                duration_ms=int((time.monotonic() - t0) * 1000))
            self.event_log.emit("tool_end", {
                "call_id": spec.call_id, "tool": spec.tool_name,
                "ok": outcome.ok, "duration_ms": outcome.duration_ms})
            return outcome
        except Exception as exc:  # worker 异常归一化，不穿透主循环
            logger.warning("工具 %s(%s) worker 异常: %s", spec.tool_name,
                           spec.call_id, str(exc)[:300])
            outcome = ToolOutcome(
                index=spec.index, call_id=spec.call_id, ok=False,
                result_text=f"工具执行异常: {str(exc)[:300]}",
                error_code="upstream_error",
                duration_ms=int((time.monotonic() - t0) * 1000))
            self.event_log.emit("tool_end", {
                "call_id": spec.call_id, "tool": spec.tool_name,
                "ok": False, "error": "upstream_error"})
            return outcome
        finally:
            end_invocation(tok)

    @staticmethod
    def _finish_outcome(fut, spec: ToolCallSpec) -> ToolOutcome:
        try:
            outcome = fut.result()
        except Exception as exc:  # 并发调度层兜底（与 worker 内归一化双保险）
            logger.warning("工具 %s(%s) 调度异常: %s", spec.tool_name, spec.call_id,
                           str(exc)[:300])
            outcome = ToolOutcome(index=spec.index, call_id=spec.call_id, ok=False,
                                  result_text=f"工具执行异常: {str(exc)[:300]}",
                                  error_code="upstream_error")
        return outcome
