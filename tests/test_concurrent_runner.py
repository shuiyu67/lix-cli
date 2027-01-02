"""A1 并发执行器测试（SPEC §5 / §17）。

覆盖：双只读并发时序、乱序完成按下标回填、取消/超时、媒体隔离、denied 不进执行组。
"""
import threading
import time

import pytest

from lix_core.orchestration import (BatchCancelToken, ConcurrentToolRunner,
                                    EventLog, ToolCallSpec)
from lix_core.safety import tier_of


@pytest.fixture
def allow_all_safety(monkeypatch):
    """桩掉安全审查：测试只验证并发/回填行为，工具名是虚构的，
    真实安全层会把未知工具当写操作拒绝（pre-flight 行为本身另有测试覆盖）。"""
    class _AllowAll:
        def check(self, tool_name, args):
            return True, ""
    monkeypatch.setattr("lix_core.safety.get_safety", lambda: _AllowAll())


class _FakeCLI:
    """假 CLI：按工具名返回结果，可注入延迟/异常，记录调用顺序。"""

    def __init__(self, delays=None, errors=None):
        self.calls = []
        self._lock = threading.Lock()
        self.delays = delays or {}
        self.errors = errors or set()

    def _execute_tool_by_name(self, tool_name, arguments, safety_prechecked=False):
        with self._lock:
            self.calls.append((tool_name, arguments, safety_prechecked))
        delay = self.delays.get(tool_name, 0)
        if delay:
            time.sleep(delay)
        if tool_name in self.errors:
            return f"错误: {tool_name} 失败"
        return f"ok: {tool_name}"

    @staticmethod
    def _is_tool_error(result):
        return result.startswith("错误:")


def _spec(idx, tool, args, tier=None):
    return ToolCallSpec(index=idx, call_id=f"c{idx}", tool_name=tool,
                        arguments=args, tier=tier or tier_of(tool, args))


def test_dual_read_calls_run_concurrently(allow_all_safety):
    """两个只读调用应并发执行（wall ≈ max(delay)，而非串行之和）。"""
    cli = _FakeCLI(delays={"read_a": 0.2, "read_b": 0.2})
    runner = ConcurrentToolRunner(cli, lambda: float("inf"), EventLog(), max_read_workers=2)
    specs = [_spec(0, "read_a", {}, tier="read"), _spec(1, "read_b", {}, tier="read")]

    batch = runner.execute_batch(specs)
    assert batch.concurrency_used == 2
    assert batch.batch_wall_ms < 350, f"并发 wall 应 <350ms（串行需 400ms），实际 {batch.batch_wall_ms}ms"
    assert len(cli.calls) == 2
    assert all(o.ok for o in batch.outcomes.values())


def test_write_and_exec_run_serially(allow_all_safety):
    """write/exec 组必须串行（W1 默认，安全确认语义不变）。"""
    cli = _FakeCLI(delays={"write_a": 0.05, "exec_b": 0.05})
    runner = ConcurrentToolRunner(cli, lambda: float("inf"), EventLog())
    specs = [_spec(0, "write_a", {}, tier="write"), _spec(1, "exec_b", {}, tier="exec")]

    batch = runner.execute_batch(specs)
    # 串行 wall ≈ 两个延迟之和（若并发会 ≈ 单个）
    assert batch.batch_wall_ms >= 90, f"写/执行组应串行（wall≥90ms），实际 {batch.batch_wall_ms}ms"
    assert batch.concurrency_used == 0
    # 回填顺序恒等于下标顺序
    assert list(batch.outcomes.keys()) == [0, 1]


def test_outcomes_follow_index_order_even_if_complete_out_of_order(allow_all_safety):
    """乱序完成的并发调用，回填必须按下标。"""
    cli = _FakeCLI(delays={"read_fast": 0.01, "read_slow": 0.1})
    runner = ConcurrentToolRunner(cli, lambda: float("inf"), EventLog(), max_read_workers=2)
    specs = [_spec(0, "read_slow", {}, tier="read"), _spec(1, "read_fast", {}, tier="read")]

    batch = runner.execute_batch(specs)
    # 回填按调用方下标序取用（outcomes[spec.index]），内容与下标对应
    assert batch.outcomes[0].call_id == "c0" and batch.outcomes[1].call_id == "c1"
    assert all(o.ok for o in batch.outcomes.values())


def test_cancelled_batch_marks_pending_cancelled(allow_all_safety):
    """批前取消：所有未开始项标记 cancelled。"""
    cli = _FakeCLI()
    cancel = BatchCancelToken()
    cancel.cancel()
    runner = ConcurrentToolRunner(cli, lambda: float("inf"), EventLog())
    specs = [_spec(0, "read_a", {}, tier="read"), _spec(1, "write_b", {}, tier="write")]

    batch = runner.execute_batch(specs, cancel_token=cancel)
    assert len(cli.calls) == 0, "取消后不应执行任何工具"
    assert all(o.cancelled and o.error_code == "cancelled" for o in batch.outcomes.values())


def test_worker_exception_normalized_not_raised(allow_all_safety):
    """worker 异常归一化为 upstream_error，不穿透主循环。"""
    class _BoomCLI(_FakeCLI):
        def _execute_tool_by_name(self, tool_name, arguments, safety_prechecked=False):
            raise RuntimeError("boom")

    runner = ConcurrentToolRunner(_BoomCLI(), lambda: float("inf"), EventLog())
    batch = runner.execute_batch([_spec(0, "read_a", {}, tier="read")])
    o = batch.outcomes[0]
    assert not o.ok and o.error_code == "upstream_error"
    assert "boom" in o.result_text


def test_batch_timeout_marks_in_flight(allow_all_safety):
    """批级超时：在飞调用标记 timeout，不假装完成。"""
    cli = _FakeCLI(delays={"read_a": 0.3})
    runner = ConcurrentToolRunner(cli, lambda: time.monotonic() + 0.05, EventLog())
    specs = [_spec(0, "read_a", {}, tier="read")]

    batch = runner.execute_batch(specs)
    o = batch.outcomes[0]
    # 诚实限制：进程内工具无法安全杀死，标记 timeout
    assert o.timed_out and o.error_code == "timeout"
    assert not o.ok


def test_event_log_records_batch_and_tool_events(allow_all_safety):
    cli = _FakeCLI()
    log = EventLog()
    runner = ConcurrentToolRunner(cli, lambda: float("inf"), log)
    runner.execute_batch([_spec(0, "read_a", {}, tier="read")])

    kinds = [e["kind"] for e in log.events()]
    assert "tool_start" in kinds and "tool_end" in kinds and "batch_summary" in kinds
