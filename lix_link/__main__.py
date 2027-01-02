"""支持 python -m lix_link 直接启动节点守护进程。"""

from lix_link.daemon import main

if __name__ == "__main__":
    raise SystemExit(main())
