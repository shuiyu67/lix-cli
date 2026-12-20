// 端到端联调：在 Node 里按 Operit2 ToolPkg API 2.0.1 的语义 mock 宿主，
// 加载编译产物 dist/lix_bridge.js，连真实运行的 Python Lix Bridge 服务端。
//
// 用法：LIX_E2E_PORT=xxxx LIX_E2E_TOKEN=yyyy node test/e2e_node.mjs
// 退出码 0 表示全部断言通过；非 0 时 stdout 里有具体失败项。

import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";
import fs from "node:fs";

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const pluginPath = path.join(here, "..", "dist", "lix_bridge.js");

const PORT = Number(process.env.LIX_E2E_PORT || 0);
const TOKEN = process.env.LIX_E2E_TOKEN || "secret-token-1";
const HOST = "127.0.0.1";
if (!PORT) {
    console.error("LIX_E2E_PORT 未设置");
    process.exit(2);
}

// ── mock 宿主：Tools.Net.webSocket / Tools.System.sleep / Tools.Files.readBinary ──
const handles = new Map();
const intermediate = [];
const env = { LIX_BRIDGE_HOST: HOST, LIX_BRIDGE_PORT: String(PORT), LIX_BRIDGE_TOKEN: TOKEN };

function makeHandle(ws) {
    const handle = "h" + (handles.size + 1);
    const queue = [];
    let closed = false;
    const push = (ev) => queue.push(ev);
    ws.addEventListener("open", () => push({ type: "opened" }));
    ws.addEventListener("message", (e) => push({ type: "message", text: String(e.data) }));
    ws.addEventListener("close", () => { closed = true; push({ type: "closed" }); });
    ws.addEventListener("error", () => push({ type: "error", message: "connection error" }));
    handles.set(handle, { ws, queue, isClosed: () => closed });
    return handle;
}

globalThis.getEnv = (k) => env[k];
globalThis.sendIntermediateResult = (v) => intermediate.push(v);
globalThis.complete = () => {};

globalThis.Tools = {
    Net: {
        async webSocket(op) {
            if (op.op === "open") {
                const ws = new WebSocket(op.url);
                return { op: "open", handle: makeHandle(ws) };
            }
            const h = handles.get(op.handle);
            if (!h) throw new Error("bad handle " + op.handle);
            if (op.op === "send") {
                if (h.ws.readyState !== 1) throw new Error("socket not open");
                h.ws.send(op.text);
                return { op: "send" };
            }
            if (op.op === "read") {
                const events = h.queue.splice(0, h.queue.length);
                return { op: "read", events };
            }
            if (op.op === "close") {
                try { h.ws.close(); } catch (_e) {}
                handles.delete(op.handle);
                return { op: "close" };
            }
            throw new Error("unknown op " + op.op);
        },
    },
    System: {
        sleep: (ms) => new Promise((r) => setTimeout(r, Math.min(ms, 20))),
    },
    Files: {
        async readBinary(p) {
            const buf = fs.readFileSync(p);
            return { path: p, contentBase64: buf.toString("base64"), size: buf.length };
        },
    },
};

// ── 加载插件（单文件脚本包：直接 require 即可，exports 挂到模块对象上） ──
require(pluginPath);
const exportsObj = require.cache[require.resolve(pluginPath)].exports;

const results = [];
function check(name, cond, detail) {
    results.push({ name, ok: !!cond, detail });
    console.log(`${cond ? "PASS" : "FAIL"} ${name}${cond ? "" : " :: " + JSON.stringify(detail)}`);
}

const baseParams = { host: HOST, port: String(PORT), token: TOKEN };

try {
    // 1) 冒烟：必填参数校验（缺 token 且无 env 时抛中文错误）
    const savedToken = env.LIX_BRIDGE_TOKEN;
    delete env.LIX_BRIDGE_TOKEN;
    let threw = "";
    try { await exportsObj.send_message({ message: "x", host: HOST, port: String(PORT) }); }
    catch (e) { threw = String(e && e.message || e); }
    env.LIX_BRIDGE_TOKEN = savedToken;
    check("缺 token 报中文错", threw.includes("缺少 token"), threw);

    // 2) usage_guide 是纯本地函数
    const guide = await exportsObj.usage_guide();
    check("usage_guide 返回步骤", guide.success === true && Array.isArray(guide.data.steps) && guide.data.steps.length >= 4, guide);

    // 3) check_status（走环境变量配置）
    const st = await exportsObj.check_status({});
    check("check_status 在线", st.success === true && st.data.online === true && st.data.version, st);

    // 4) send_message：流式进度 + 完整回答 + 工具事件
    intermediate.length = 0;
    const msg = await exportsObj.send_message({ ...baseParams, message: "帮我看看项目", timeout_seconds: "30" });
    check("send_message 成功", msg.success === true, msg);
    check("send_message 正文", msg.data && msg.data.reply === "第一段第二段", msg);
    check("send_message 工具调用 2 条", msg.data && msg.data.tool_calls.length === 2, msg.data && msg.data.tool_calls);
    check("tool calling→success",
        msg.data.tool_calls[0].status === "calling" && msg.data.tool_calls[1].status === "success"
        && msg.data.tool_calls[1].result === "a.txt", msg.data.tool_calls);
    check("有中间进度推送", intermediate.some((x) => x.type === "delta") && intermediate.some((x) => x.type === "tool"), intermediate);
    check("notice 透传", msg.data && msg.data.notice && msg.data.notice.includes("截断"), msg.data && msg.data.notice);
    const allDelta = intermediate.filter((x) => x.type === "delta").map((x) => x.text).join("");
    check("delta 拼起来等于正文", allDelta === "第一段第二段", allDelta);
    check("thinking 透传", intermediate.some((x) => x.type === "thinking"), intermediate.filter((x) => x.type === "thinking"));

    // 5) send_file：手机文件上传给 PC
    const tmpFile = path.join(here, "e2e_upload_memo.txt");
    fs.writeFileSync(tmpFile, "这是手机上的文件内容 12345", "utf8");
    const sent = await exportsObj.send_file({ ...baseParams, path: tmpFile, text: "请总结", timeout_seconds: "30" });
    fs.unlinkSync(tmpFile);
    check("send_file 成功", sent.success === true, sent);
    check("send_file 回复非空", sent.data && sent.data.reply === "第一段第二段", sent);

    // 6) 错误路径：token 错
    let badToken = "";
    try { await exportsObj.send_message({ host: HOST, port: String(PORT), token: "wrong-token-xx", message: "hi", timeout_seconds: "10" }); }
    catch (e) { badToken = String(e && e.message || e); }
    check("token 错报中文错", badToken.includes("token 错误") || badToken.includes("auth"), badToken);

    // 7) 错误路径：端口没人监听
    let noServer = "";
    try { await exportsObj.check_status({ host: HOST, port: "1", token: TOKEN }); }
    catch (e) { noServer = String(e && e.message || e); }
    check("连不上报中文错", noServer.length > 0 && !noServer.includes("bad handle"), noServer);
} catch (e) {
    check("未捕获异常", false, String(e && e.stack || e));
}

const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} passed`);
process.exit(failed.length ? 1 : 0);
