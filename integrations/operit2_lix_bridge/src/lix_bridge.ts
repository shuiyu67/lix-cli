/*
METADATA
{
    "name": "lix_bridge",
    "api_version": "2.0.1",
    "display_name": {
        "zh": "Lix CLI 桥接",
        "en": "Lix CLI Bridge",
        "default": "Lix CLI Bridge"
    },
    "description": {
        "zh": "把手机上的 Operit2 连到电脑上的 Lix CLI：发消息让电脑上的 AI 干活，流式回传回答与工具调用状态，支持上传文件给电脑。需要电脑端先运行 Lix CLI 并执行 /remote bridge <token>。",
        "en": "Bridge Operit2 on your phone to Lix CLI on your computer: send a message, stream the answer and tool status back, and upload files to the PC. Requires Lix CLI running with /remote bridge <token> on the computer.",
        "default": "Bridge Operit2 on your phone to Lix CLI on your computer."
    },
    "author": ["lix-cli"],
    "category": "Development",
    "env": [
        {
            "name": "LIX_BRIDGE_HOST",
            "description": {
                "zh": "电脑 IP（局域网），例如 192.168.1.10",
                "en": "PC IP address on the LAN, e.g. 192.168.1.10",
                "default": "PC IP address on the LAN"
            },
            "required": false
        },
        {
            "name": "LIX_BRIDGE_PORT",
            "description": {
                "zh": "Lix Bridge 端口，默认 9080",
                "en": "Lix Bridge port, default 9080",
                "default": "9080"
            },
            "required": false
        },
        {
            "name": "LIX_BRIDGE_TOKEN",
            "description": {
                "zh": "与电脑端 /remote bridge 相同的 token（至少 8 位）",
                "en": "Token matching /remote bridge on the PC (at least 8 chars)",
                "default": "Bridge token"
            },
            "required": false
        }
    ],
    "tools": [
        {
            "name": "send_message",
            "description": {
                "zh": "向电脑上的 Lix CLI 发送一条消息，等待 AI 处理并返回完整回答。回答会边生成边回传进度。",
                "en": "Send a message to Lix CLI on the PC, wait for the AI turn and return the full answer with live progress.",
                "default": "Send a message to Lix CLI on the PC."
            },
            "parameters": [
                {
                    "name": "message",
                    "description": {
                        "zh": "要发给电脑端 AI 的内容",
                        "en": "Message content for the PC-side AI",
                        "default": "Message content"
                    },
                    "type": "string",
                    "required": true
                },
                {
                    "name": "timeout_seconds",
                    "description": {
                        "zh": "等待上限（秒），默认 300",
                        "en": "Wait limit in seconds, default 300",
                        "default": "300"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "host",
                    "description": {
                        "zh": "电脑 IP，不填则用环境变量 LIX_BRIDGE_HOST",
                        "en": "PC IP, defaults to env LIX_BRIDGE_HOST",
                        "default": "PC IP"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "port",
                    "description": {
                        "zh": "端口，默认 9080",
                        "en": "Port, default 9080",
                        "default": "9080"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "token",
                    "description": {
                        "zh": "连接 token，不填则用环境变量 LIX_BRIDGE_TOKEN",
                        "en": "Token, defaults to env LIX_BRIDGE_TOKEN",
                        "default": "Token"
                    },
                    "type": "string",
                    "required": false
                }
            ]
        },
        {
            "name": "send_file",
            "description": {
                "zh": "把手机上的一个文件发给电脑上的 Lix CLI，并让 AI 处理（可附带说明文字）。",
                "en": "Send a file from the phone to Lix CLI on the PC and let the AI process it, with optional text.",
                "default": "Send a phone file to Lix CLI."
            },
            "parameters": [
                {
                    "name": "path",
                    "description": {
                        "zh": "手机上的文件路径（VFS 路径）",
                        "en": "File path on the phone (VFS path)",
                        "default": "File path"
                    },
                    "type": "string",
                    "required": true
                },
                {
                    "name": "text",
                    "description": {
                        "zh": "随文件一起发给 AI 的说明",
                        "en": "Text sent to the AI along with the file",
                        "default": "Optional text"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "timeout_seconds",
                    "description": {
                        "zh": "等待上限（秒），默认 300",
                        "en": "Wait limit in seconds, default 300",
                        "default": "300"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "host",
                    "description": {
                        "zh": "电脑 IP，不填则用环境变量 LIX_BRIDGE_HOST",
                        "en": "PC IP, defaults to env LIX_BRIDGE_HOST",
                        "default": "PC IP"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "port",
                    "description": {
                        "zh": "端口，默认 9080",
                        "en": "Port, default 9080",
                        "default": "9080"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "token",
                    "description": {
                        "zh": "连接 token，不填则用环境变量 LIX_BRIDGE_TOKEN",
                        "en": "Token, defaults to env LIX_BRIDGE_TOKEN",
                        "default": "Token"
                    },
                    "type": "string",
                    "required": false
                }
            ]
        },
        {
            "name": "check_status",
            "description": {
                "zh": "检查电脑上的 Lix Bridge 是否在线、是否正在处理消息，以及 Lix CLI 版本。",
                "en": "Check whether Lix Bridge on the PC is online and busy, and report the Lix CLI version.",
                "default": "Check Lix Bridge status."
            },
            "parameters": [
                {
                    "name": "host",
                    "description": {
                        "zh": "电脑 IP，不填则用环境变量 LIX_BRIDGE_HOST",
                        "en": "PC IP, defaults to env LIX_BRIDGE_HOST",
                        "default": "PC IP"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "port",
                    "description": {
                        "zh": "端口，默认 9080",
                        "en": "Port, default 9080",
                        "default": "9080"
                    },
                    "type": "string",
                    "required": false
                },
                {
                    "name": "token",
                    "description": {
                        "zh": "连接 token，不填则用环境变量 LIX_BRIDGE_TOKEN",
                        "en": "Token, defaults to env LIX_BRIDGE_TOKEN",
                        "default": "Token"
                    },
                    "type": "string",
                    "required": false
                }
            ]
        },
        {
            "name": "usage_guide",
            "description": {
                "zh": "什么时候用、怎么用 lix_bridge 的说明。",
                "en": "When and how to use lix_bridge.",
                "default": "Usage guide for lix_bridge."
            },
            "advice": true
        }
    ]
}
*/

/// <reference path="../types/v201/index.d.ts" />

/** 一条 WebSocket 事件（与 docs/WEBSOCKET.md 的事件结构对应）。 */
type WsEvent = { type: string; text?: string; message?: string };

/** 一次工具调用事件的记录。 */
type ToolEventRecord = { tool: string; status: string; args?: string; result?: string };

const DEFAULT_PORT = 9080;
const DEFAULT_TIMEOUT_SEC = 300;
const MAX_UPLOAD_BASE64_CHARS = 3 * 1024 * 1024; // 单条发送上限 4 MiB，留余量
const POLL_INTERVAL_MS = 50;

function envValue(key: string): string {
    try {
        if (typeof getEnv === "function") {
            const v = getEnv(key);
            if (typeof v === "string" && v.trim()) {
                return v.trim();
            }
        }
    } catch (_e) {
        // 环境变量不可用时退回参数
    }
    return "";
}

function resolveConfig(params: Record<string, unknown>): { host: string; port: number; token: string } {
    const host = String(params.host || envValue("LIX_BRIDGE_HOST") || "").trim();
    const portRaw = String(params.port || envValue("LIX_BRIDGE_PORT") || DEFAULT_PORT).trim();
    const token = String(params.token || envValue("LIX_BRIDGE_TOKEN") || "").trim();
    const port = Number(portRaw);

    if (!host) {
        throw new Error("缺少电脑地址：请传 host 参数，或设置环境变量 LIX_BRIDGE_HOST（在电脑上执行 /remote ip 可查看）");
    }
    if (!Number.isFinite(port) || port <= 0 || port > 65535) {
        throw new Error(`端口无效: ${portRaw}`);
    }
    if (!token) {
        throw new Error("缺少 token：请传 token 参数，或设置环境变量 LIX_BRIDGE_TOKEN（与电脑端 /remote bridge <token> 一致）");
    }
    return { host, port, token };
}

function resolveTimeout(params: Record<string, unknown>): number {
    const raw = Number(String(params.timeout_seconds || "").trim() || DEFAULT_TIMEOUT_SEC);
    if (!Number.isFinite(raw) || raw <= 0) {
        return DEFAULT_TIMEOUT_SEC;
    }
    return Math.min(raw, 3600);
}

/** 向 Operit 界面推送中间进度（不支持的宿主静默忽略）。 */
function notify(payload: Record<string, unknown>): void {
    try {
        if (typeof sendIntermediateResult === "function") {
            sendIntermediateResult(payload);
        }
    } catch (_e) {
        // 中间结果只是展示，失败不影响主流程
    }
}

async function wsSend(handle: string, text: string): Promise<void> {
    const r = await Tools.Net.webSocket({ op: "send", handle, text });
    if (r.op !== "send") {
        throw new Error("WebSocket 发送失败");
    }
}

async function wsRead(handle: string): Promise<WsEvent[]> {
    const r = await Tools.Net.webSocket({ op: "read", handle });
    if (r.op !== "read") {
        return [];
    }
    return (r.events || []) as unknown as WsEvent[];
}

async function wsClose(handle: string): Promise<void> {
    try {
        await Tools.Net.webSocket({ op: "close", handle });
    } catch (_e) {
        // 已断开时 close 可能报错，忽略
    }
}

/**
 * 持续读取事件，直到 onJson 返回 true（表示已拿到终止帧）。
 * 期间遇到 error/closed 事件直接抛错。
 */
async function pump(
    handle: string,
    deadline: number,
    onJson: (obj: Record<string, unknown>) => boolean
): Promise<Record<string, unknown>> {
    while (Date.now() < deadline) {
        const events = await wsRead(handle);
        for (const ev of events) {
            if (ev.type === "message" && typeof ev.text === "string") {
                let obj: Record<string, unknown>;
                try {
                    obj = JSON.parse(ev.text) as Record<string, unknown>;
                } catch (_e) {
                    continue;
                }
                if (obj && typeof obj === "object" && onJson(obj)) {
                    return obj;
                }
            } else if (ev.type === "error") {
                throw new Error(`WebSocket 错误: ${ev.message || "未知"}`);
            } else if (ev.type === "closed") {
                throw new Error("PC 端关闭了连接（电脑上的 Lix CLI 是否已退出？）");
            }
        }
        await Tools.System.sleep(POLL_INTERVAL_MS);
    }
    throw new Error("等待 PC 端响应超时");
}

/** 打开连接并完成 token 认证，返回句柄。 */
async function connect(cfg: { host: string; port: number; token: string }): Promise<string> {
    const url = `ws://${cfg.host}:${cfg.port}/`;
    const opened = await Tools.Net.webSocket({ op: "open", url, connect_timeout_seconds: 20 });
    if (opened.op !== "open") {
        throw new Error("WebSocket 打开失败");
    }
    const handle = opened.handle;
    try {
        // 先等 opened 事件（收到后才能发送）
        const openDeadline = Date.now() + 20000;
        let isOpen = false;
        while (!isOpen && Date.now() < openDeadline) {
            const events = await wsRead(handle);
            for (const ev of events) {
                if (ev.type === "opened") {
                    isOpen = true;
                } else if (ev.type === "error") {
                    throw new Error(`无法连接电脑端: ${ev.message || "未知错误"}`);
                } else if (ev.type === "closed") {
                    throw new Error("连接已关闭");
                }
            }
            if (!isOpen) {
                await Tools.System.sleep(POLL_INTERVAL_MS);
            }
        }
        if (!isOpen) {
            throw new Error("连接电脑端超时（检查 IP/端口、是否同一局域网、防火墙是否放行）");
        }
        await wsSend(handle, JSON.stringify({ type: "auth", token: cfg.token }));
        const authEv = await pump(handle, Date.now() + 10000, (o) => {
            return o.type === "auth_ok" || o.type === "auth_failed";
        });
        if (authEv.type === "auth_failed") {
            throw new Error("token 错误，PC 端拒绝了连接（检查 /remote bridge 设置的 token）");
        }
        return handle;
    } catch (e) {
        await wsClose(handle);
        throw e;
    }
}

/** 发送一轮消息并流式收集结果；由 send_message / send_file 共用。 */
async function sendTurn(
    cfg: { host: string; port: number; token: string },
    content: string,
    files: Array<{ filename: string; data: string; text: string }>,
    timeoutSec: number
): Promise<Record<string, unknown>> {
    const handle = await connect(cfg);
    const reqId = `req-${Date.now()}-${Math.floor(Math.random() * 100000)}`;
    const toolEvents: ToolEventRecord[] = [];
    let streamed = "";
    let finalText = "";
    let notice = "";
    let deltaBuf = "";
    let lastFlush = Date.now();

    const flushDelta = () => {
        if (deltaBuf) {
            notify({ type: "delta", text: deltaBuf });
            deltaBuf = "";
            lastFlush = Date.now();
        }
    };

    try {
        await wsSend(handle, JSON.stringify({ id: reqId, type: "message", content, files }));
        const deadline = Date.now() + timeoutSec * 1000;
        const finalObj = await pump(handle, deadline, (o) => {
            if (o.id && String(o.id) !== reqId) {
                return false;
            }
            switch (String(o.type || "")) {
                case "delta": {
                    const piece = String(o.delta || "");
                    streamed += piece;
                    deltaBuf += piece;
                    if (Date.now() - lastFlush >= 150) {
                        flushDelta();
                    }
                    return false;
                }
                case "thinking": {
                    const piece = String(o.delta || "");
                    if (piece) {
                        notify({ type: "thinking", text: piece });
                    }
                    return false;
                }
                case "tool": {
                    const rec: ToolEventRecord = {
                        tool: String(o.tool || ""),
                        status: String(o.status || ""),
                        args: String(o.args || ""),
                        result: String(o.result || "")
                    };
                    toolEvents.push(rec);
                    notify({ type: "tool", tool: rec.tool, status: rec.status, result: rec.result });
                    return false;
                }
                case "notice": {
                    notice = String(o.message || "");
                    if (notice) {
                        notify({ type: "notice", text: notice });
                    }
                    return false;
                }
                case "done": {
                    finalText = String(o.content || "");
                    return true;
                }
                case "error": {
                    throw new Error(String(o.message || "PC 端返回错误"));
                }
                default:
                    return false;
            }
        });

        flushDelta();
        if (finalObj.type === "error") {
            throw new Error(String(finalObj.message || "PC 端返回错误"));
        }
        const reply = finalText || streamed;
        const data: Record<string, unknown> = {
            reply,
            tool_calls: toolEvents
        };
        if (notice) {
            data.notice = notice;
        }
        return {
            success: true,
            message: reply ? "电脑端已完成回复" : "电脑端没有返回正文",
            data
        };
    } finally {
        await wsClose(handle);
    }
}

async function send_message(params: Record<string, unknown>): Promise<Record<string, unknown>> {
    const cfg = resolveConfig(params);
    const content = String(params.message || "").trim();
    if (!content) {
        throw new Error("message 不能为空");
    }
    return sendTurn(cfg, content, [], resolveTimeout(params));
}

async function send_file(params: Record<string, unknown>): Promise<Record<string, unknown>> {
    const cfg = resolveConfig(params);
    const path = String(params.path || "").trim();
    if (!path) {
        throw new Error("path 不能为空");
    }
    const file = await Tools.Files.readBinary(path);
    const data = String((file as unknown as { contentBase64?: string }).contentBase64 || "");
    if (!data) {
        throw new Error(`读取文件失败或文件为空: ${path}`);
    }
    if (data.length > MAX_UPLOAD_BASE64_CHARS) {
        throw new Error(`文件过大（base64 ${data.length} 字符），请压缩到约 2MB 以内再发`);
    }
    const name = path.replace(/\\/g, "/").split("/").filter((s) => s.length > 0).pop() || "file";
    const text = String(params.text || "").trim();
    return sendTurn(cfg, text, [{ filename: name, data, text }], resolveTimeout(params));
}

async function check_status(params: Record<string, unknown>): Promise<Record<string, unknown>> {
    const cfg = resolveConfig(params);
    const handle = await connect(cfg);
    try {
        await wsSend(handle, JSON.stringify({ type: "status" }));
        const ev = await pump(handle, Date.now() + 10000, (o) => o.type === "status_result");
        return {
            success: true,
            message: "Lix Bridge 在线",
            data: {
                online: true,
                busy: Boolean(ev.busy),
                clients: Number(ev.clients || 0),
                version: String(ev.version || "")
            }
        };
    } finally {
        await wsClose(handle);
    }
}

async function usage_guide(): Promise<Record<string, unknown>> {
    return {
        success: true,
        message: "lix_bridge 使用说明",
        data: {
            steps: [
                "电脑上打开 Lix CLI（TUI 或命令行模式）",
                "在电脑上执行 /remote bridge <至少8位的token>（TUI 里同样可输入 /remote bridge ...）",
                "电脑上执行 /remote ip 查看本机 IP",
                "在 Operit2 的环境配置里填 LIX_BRIDGE_HOST / LIX_BRIDGE_PORT(默认9080) / LIX_BRIDGE_TOKEN，或每次调用时传 host/port/token",
                "用 send_message 发消息，用 send_file 发手机文件，用 check_status 检查是否在线",
                "手机和电脑需要在同一局域网；电脑防火墙需放行 9080 端口"
            ]
        }
    };
}

exports.send_message = send_message;
exports.send_file = send_file;
exports.check_status = check_status;
exports.usage_guide = usage_guide;
