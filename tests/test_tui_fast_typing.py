"""快打字丢键回归测试：流式渲染进行中连续按键，输入必须一个不少。

背景：用户报告「打字速度快的话有时候会输入不进去」。
复现路径：正文流/思考流渲染与输入同发，按键密集时若 UI 消息
处理被挤掉（或焦点丢失），输入框文本就会缺字。

断言策略：
  流式分片持续到达的同时，以零间隔连发 40 个按键（模拟快打），
  停表后轮询等 flush 追平，最终输入框文本必须等于完整按键序列。
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_tui_streaming import _StreamCli, PIECES, GAP  # noqa: E402
from lix_core.tui import LixTUI, TEXTUAL_AVAILABLE  # noqa: E402

pytestmark = pytest.mark.skipif(not TEXTUAL_AVAILABLE, reason="textual 未安装")

TYPED = "abcdefghijklmnopqrstuvwxyz0123456789ABCD"  # 40 键


async def _drive_fast_typing():
    cli = _StreamCli()
    app = LixTUI(cli)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()

        # 开跑：经 action_send_message 注入 stream_callback 后在引擎线程按
        # GAP 间隔发分片（与真实流式同型）
        app.query_one("#user-input").text = "流式渲染进行中"
        app.action_send_message()
        await asyncio.sleep(0.1)

        # 快打：40 个按键零间隔连发
        for ch in TYPED:
            await pilot.press(ch)
        typed_at = asyncio.get_running_loop().time()

        # 等流结束并让 flush/定时器追平（引擎总时长 ≈ 3×GAP）
        while app.is_generating:
            await pilot.pause(0.1)
        await pilot.pause(0.3)

        final = app.query_one("#user-input").text
        return final, typed_at


def test_fast_typing_during_stream_no_dropped_keys():
    final, _ = asyncio.run(_drive_fast_typing())
    # 只断言我们打进去的 40 个键一个不少（输入框可能还有其他残留）
    for ch in TYPED:
        assert ch in final, f"丢键: {ch!r} 不在输入框（final={final!r}）"
    # 顺序也必须对：TYPED 应作为连续子串出现（无重排/吞并）
    assert TYPED in final, f"按键序列被打断/丢失（final={final!r}）"
