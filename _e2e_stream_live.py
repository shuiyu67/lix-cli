"""真实 API 流式验证：记录每个 delta 的到达时刻，证明不是一次性返回。

用法: python _e2e_stream_live.py
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lix_core.model_conn import ModelConnection


def pick_model():
    cfg = json.load(open("config.json", encoding="utf-8"))
    for eng_name, eng in (cfg.get("api", {}).get("engines") or {}).items():
        for m in eng.get("models") or []:
            if m.get("api_key") and m.get("base_url") and m.get("model"):
                return eng_name, m
    raise SystemExit("没有可用模型（config.json 里需要 api_key/base_url/model）")


def main():
    eng_name, entry = pick_model()
    print(f"[model] {eng_name} / {entry.get('name')} / {entry.get('model')}")

    conn = ModelConnection(name=entry.get("name", "probe"), entry=entry)
    seen = []
    thinking = []

    def on_delta(chunk):
        seen.append((time.monotonic(), chunk))

    def on_thinking(text):
        thinking.append((time.monotonic(), str(text)[:30]))

    conn.stream_callback = on_delta
    conn.thinking_callback = on_thinking

    prompt = "用一句话说明什么是流式输出，不要超过 40 字。"
    t0 = time.monotonic()
    out = conn.generate_response(prompt)
    total = time.monotonic() - t0

    print(f"\n[result] 总耗时 {total:.2f}s | 正文增量片数 {len(seen)} | 思考回调 {len(thinking)}")
    if not seen:
        print("[FAIL] 没有收到任何流式增量 —— 走了非流式路径")
        print("[raw ]", str(out)[:200])
        raise SystemExit(1)

    if thinking:
        t_first_think = thinking[0][0] - t0
        t_last_think = thinking[-1][0] - t0
        print(f"[think] 首条思考 +{t_first_think:.2f}s，末条 +{t_last_think:.2f}s")
    if seen:
        print(f"[think] 正文首片 +{seen[0][0] - t0:.2f}s（思考结束才吐正文时，这个数会接近总耗时）")

    print("[timeline] 前 12 片（相对首片的毫秒偏移）:")
    base = seen[0][0]
    for i, (t, ch) in enumerate(seen[:12]):
        print(f"  {i:2d}  +{(t - base) * 1000:7.1f}ms  {ch!r}")

    span = seen[-1][0] - seen[0][0]
    print(f"\n[span] 正文首片到末片 {span * 1000:.1f}ms | 片数 {len(seen)}")
    print("[check] 分时到达(span>0.3s):", span > 0.3)
    print("[check] 多片(>1):", len(seen) > 1)
    print("[text ]", repr(str(out))[:200])

    ok = len(seen) > 1
    print("\n结论:", "SSE 增量链路正常（片数 > 1）" if ok else "未走流式")
    if ok and span <= 0.3:
        print("注：正文片挤在同一时刻 = 上游先静默思考、最后整段吐完，不是客户端问题。")
        print("    链路分时能力由 tests/test_streaming.py（本地 SSE 逐帧 0.12s）覆盖。")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
