"""机械裁定（§7.6）。

逐条执行角色自检命令，采集 exit_code；无法执行 = unverified，禁止标记 pass。
禁止出现「已全部验证」表述。
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, List


@dataclass
class CheckResult:
    name: str
    cmd: str
    exit_code: int | None
    evidence_tail: str


@dataclass
class Verdict:
    role_id: str
    status: str            # pass | fail | unverified
    checks: List[CheckResult]
    verified_by: str = "mechanical"


class MechanicalVerdict:
    def evaluate(self, role_id: str, checks: List[Dict[str, str]],
                 workdir: str = ".") -> Verdict:
        """逐条执行 self_check_cmd，返回裁定结果。

        cmd 无法执行（非零退出码或执行异常）= unverified，禁止标记 pass。
        evidence_tail 只截取命令输出末尾，避免长输出撑爆。
        """
        results: List[CheckResult] = []
        all_pass = True
        any_executed = False
        for chk in checks:
            name = chk.get("name", "")
            cmd = chk.get("cmd", "")
            if not cmd:
                results.append(CheckResult(name=name, cmd=cmd, exit_code=None,
                                           evidence_tail="（未配置自检命令）"))
                continue
            try:
                proc = subprocess.run(cmd, shell=True, cwd=workdir,
                                      capture_output=True, text=True, timeout=120)
                exit_code = proc.returncode
                tail = ((proc.stdout or "") + (proc.stderr or "")).strip()[-300:]
                any_executed = True
                if exit_code != 0:
                    all_pass = False
            except subprocess.TimeoutExpired:
                exit_code = None
                tail = "（自检命令超时）"
                all_pass = False
            except Exception as e:
                exit_code = None
                tail = f"（执行失败: {str(e)[:100]}）"
                all_pass = False
            results.append(CheckResult(name=name, cmd=cmd, exit_code=exit_code,
                                       evidence_tail=tail))

        any_unverified = any(c.exit_code is None for c in results)
        any_failed = any(c.exit_code not in (0, None) for c in results)
        if not any_executed:
            # 没有可执行的检查：unverified，不宣称已验证
            status = "unverified"
        elif any_unverified:
            # 任一检查无法执行则禁止标 pass；有明确失败优先 fail，否则 unverified
            status = "fail" if any_failed else "unverified"
        else:
            status = "pass" if all_pass else "fail"
        return Verdict(role_id=role_id, status=status, checks=results,
                       verified_by="mechanical")

    @staticmethod
    def summarize(verdict: Verdict) -> str:
        """汇总裁定文本。禁止「已全部验证」表述。"""
        lines = [f"[{verdict.role_id}] 裁定: {verdict.status}（机械验证）"]
        for c in verdict.checks:
            tag = {0: "通过", None: "未验证"}.get(c.exit_code, f"退出码 {c.exit_code}")
            lines.append(f"  - {c.name}: {tag}")
            if c.evidence_tail:
                lines.append(f"      {c.evidence_tail[:120]}")
        return "\n".join(lines)
