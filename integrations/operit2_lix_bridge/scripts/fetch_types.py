"""拉取 Operit2 官方 ToolPkg 类型声明（v2.0.1）到 ../types/v201/。

types/ 不入库（外部版权文件，705KB / 33 个文件）。需要重新编译插件时先跑这个脚本：

    python integrations/operit2_lix_bridge/scripts/fetch_types.py

来源：https://github.com/AAswordman/Operit2  plugins/types/v201/
"""
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.abspath(os.path.join(HERE, "..", "types", "v201"))
API = "https://api.github.com/repos/AAswordman/Operit2/contents/plugins/types/v201"
RAW = "https://raw.githubusercontent.com/AAswordman/Operit2/main/plugins/types/v201/"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "lix-cli-type-fetch"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def main():
    os.makedirs(TARGET, exist_ok=True)
    try:
        listing = json.loads(_get(API).decode("utf-8"))
    except Exception as e:
        print(f"列出目录失败: {e}")
        return 1
    names = [item["name"] for item in listing if item.get("type") == "file"]
    ok = 0
    for name in names:
        try:
            data = _get(RAW + name)
            with open(os.path.join(TARGET, name), "wb") as f:
                f.write(data)
            ok += 1
        except Exception as e:
            print(f"下载 {name} 失败: {e}")
    print(f"已下载 {ok}/{len(names)} 个文件到 {TARGET}")
    return 0 if ok == len(names) else 1


if __name__ == "__main__":
    sys.exit(main())
