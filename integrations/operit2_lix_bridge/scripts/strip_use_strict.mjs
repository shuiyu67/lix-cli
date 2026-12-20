// 去掉 tsc 产物开头的 "use strict"; —— Operit2 要求 /* METADATA ... */ 位于脚本文件开头。
// 纯脚本包没有模块导入，去掉严格模式指令不影响行为（METADATA 块之后的所有代码照常执行）。
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const target = path.join(here, "..", "dist", "lix_bridge.js");
let src = fs.readFileSync(target, "utf8");
const before = src;
src = src.replace(/^\s*"use strict";\s*\r?\n/, "");
if (src === before) {
    console.log("dist/lix_bridge.js: 无需处理");
} else {
    fs.writeFileSync(target, src, "utf8");
    console.log("dist/lix_bridge.js: 已去掉开头 use strict");
}
if (!src.startsWith("/*")) {
    console.error("错误: 产物未以 /* METADATA 开头");
    process.exit(1);
}
