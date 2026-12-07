#!/usr/bin/env python3
"""Deterministic workflow gate, test stamp pool, one-pack QA packager & syncer for luoqi-workflow."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import pathlib
import re
import subprocess
import sys
import time

SOFT_LIMITS = {
    "AGENTS.md": 60,
    "docs/SPEC.md": 300,
    "docs/STATE.md": 60,
    "docs/QA_REPORT.md": 65,
}
UNATTENDED_LOCKED = {"docs/SPEC.md", "AGENTS.md"}
GATE_SELF_RE = re.compile(r"^scripts/wf_gate\.[^/]+$")
TEST_INFRA_RE = re.compile(
    r"(^|/)(conftest\.py|run_tests\.[^/]+|pytest\.ini|vitest\.config\.[^/]+|jest\.config\.[^/]+|pyproject\.toml|package\.json)$"
)
DATED_HEADING_RE = re.compile(r"(?m)^#+\s*20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}")
ANCHOR_RE = r"^chore\((init|migrate|plan)\):"
BYPASS_STAMP_RE = re.compile(r"^chore\((init|migrate|plan|qa)\):")
UE_EXT_RE = re.compile(r"\.(html|js|mjs|cjs|ts|jsx|tsx)$", re.I)
UE_DIFF_RE = re.compile(r"(fetch\(|[\"']?status[\"']?\s*[=:]\s*[45]\d\d|HTTPException|send_error|argparse|confirm\(|modal|toast|loading)", re.I)

L2_CHAOS_CHECKLIST = [
    "1. Oracle 真值对账：对核心计算/统计/导出，用独立脚本直接算样本真值对比输出（禁只看自洽）。",
    "2. 边界与注入：0行/空值/null vs 0/`>15`位长ID防转float64精度丢失/`</script>` HTML注入/路径空格中文。",
    "3. 竞态与状态隔离：连点幂等/只读浅拷贝防跨请求串台/双用户并发防全局缓存或临时文件污染。",
    "4. 契约与成本护栏：`413/504`分块或异步化、色板登记校验、查看/导出绝对 0 次外部付费 API 调用。",
]

L2_UE_CHECKLIST = [
    "1. 等待焦虑：异步/耗时操作有无 loading/禁用态及人话失败重试出口？（STATE 已声明全局拦截器接管则免重复报错）",
    "2. 丢失焦虑：编辑态有无保存状态、不可逆删除/覆盖有无二次确认？",
    "3. 迷失焦虑：筛选/只读/0结果空态是否可见当前状态与恢复出口（禁白屏）？",
    "4. 操作摩擦：禁裸露底层码/堆栈（如 rid/423），弹窗支持 ESC/外点关闭，局部刷新保滚动位置；仅4类硬伤（卡死无出口/静默失败/误删无确认/底层码裸露）入 B-xx [UE]，余项进 D-xx；L2 矩阵标「🔍 静态过审（待 L3 实机）」。",
]
STAMP_IGNORE_FILES = {"docs/STATE.md", "docs/QA_REPORT.md", "docs/SPEC.md"}
STAMP_IGNORE_PREFIXES = ("tests/qa_regression/",)
CODE_EXT_RE = re.compile(r"\.(py|js|mjs|cjs|ts|tsx|jsx|go|rs|java|rb|php|sh|ps1|sql|html)$", re.I)
CRITICAL_PATH_KW_RE = re.compile(
    r"(db|sql|migration|auth|lock|sync|export|schema|security|payment|deploy|dockerfile|procfile)",
    re.I,
)
CRITICAL_DIFF_KW_RE = re.compile(
    r"(CREATE\s+TABLE|ALTER\s+TABLE|DROP\s+TABLE|allow_paths|x-iam-user|threading\.|Lock\(|os\.environ|receive_bundle)",
    re.I,
)
T1_CONTRACT = [
    "1. 体积与回合硬限：只审 `git diff -U5`（最多局部读 1–2 个直接调用方），回归文件严格 ≤150 行，报告 ≤40 行。",
    "2. 强制「1+1+1」最小用例配方（缺一不可）：① 1 个主流程真值断言（禁 mock 核心被测函数，仅允许 mock 外部付费 API）；② 1 个边界/脏数据断言（0 行/null/空串/越界/重复提交）；③ 1 个负向错误断言（非法或越权请求须显式返回非 0/400/403）。",
    "3. T1 允许 DEV 交测时跳过全量慢测试（`--skip-stamp` + 秒级靶向单测），由 `--pre-deploy` 统一收口兜底。",
]


def run_git(*args: str, cwd: str | pathlib.Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(cwd) if cwd else None,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )


def git_common_dir() -> pathlib.Path:
    res = run_git("rev-parse", "--git-common-dir")
    if res.returncode != 0:
        raise RuntimeError("Not inside a git repository.")
    p = pathlib.Path(res.stdout.strip())
    return p if p.is_absolute() else (pathlib.Path.cwd() / p).resolve()


def read_list(path: pathlib.Path) -> list[str]:
    if not path.exists():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]


def write_list_cap(path: pathlib.Path, items: list[str], cap: int) -> None:
    seen: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    if len(seen) > cap:
        seen = seen[-cap:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(seen) + ("\n" if seen else ""), encoding="utf-8")


def append_unique(path: pathlib.Path, value: str, cap: int) -> None:
    items = [x for x in read_list(path) if x != value]
    items.append(value)
    write_list_cap(path, items, cap)


def is_qa_allowed(path: str) -> bool:
    return path == "docs/QA_REPORT.md" or path.startswith("tests/qa_regression/")


def is_gate_self(path: str) -> bool:
    return bool(GATE_SELF_RE.match(path))


def parse_dirty_paths(porcelain_z: str) -> list[str]:
    tokens = porcelain_z.split("\0")
    paths: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tok:
            i += 1
            continue
        xy, path = tok[:2], tok[3:].replace("\\", "/")
        paths.append(path)
        if "R" in xy or "C" in xy:
            i += 1
            if i < len(tokens) and tokens[i]:
                paths.append(tokens[i].replace("\\", "/"))
        i += 1
    return paths


def commit_files(sha: str) -> list[str]:
    res = run_git("diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "-z", sha)
    if res.returncode != 0:
        return []
    return [p.replace("\\", "/") for p in res.stdout.split("\0") if p]


def git_show_text(rev: str, rel: str) -> str:
    res = run_git("show", f"{rev}:{rel}")
    return res.stdout if res.returncode == 0 else ""


def code_tree_fingerprint(rev: str = "HEAD") -> str:
    res = run_git("ls-tree", "-r", "--full-tree", rev)
    if res.returncode != 0:
        return ""
    kept: list[str] = []
    for line in res.stdout.splitlines():
        if "\t" not in line:
            continue
        meta, path = line.split("\t", 1)
        norm = path.replace("\\", "/")
        if norm in STAMP_IGNORE_FILES or any(norm.startswith(pfx) for pfx in STAMP_IGNORE_PREFIXES):
            continue
        kept.append(f"{meta}\t{norm}")
    kept.sort()
    digest = hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest()[:24]
    return f"code:{digest}"


def has_valid_stamp(rev: str, stamps: list[str]) -> bool:
    stamp_set = set(stamps)
    tree_sha = run_git("rev-parse", f"{rev}^{{tree}}").stdout.strip()
    if tree_sha and tree_sha in stamp_set:
        return True
    code_fp = code_tree_fingerprint(rev)
    return bool(code_fp and code_fp in stamp_set)


def extract_critical_paths_from_agents(rev: str | None = None) -> list[str]:
    text = git_show_text(rev, "AGENTS.md") if rev else (
        pathlib.Path("AGENTS.md").read_text(encoding="utf-8", errors="replace") if pathlib.Path("AGENTS.md").exists() else ""
    )
    patterns: list[str] = []
    for line in text.splitlines():
        if "critical_paths" not in line.lower():
            continue
        m = re.split(r"[:：]", line, maxsplit=1)
        if len(m) < 2:
            continue
        rhs = re.sub(r"[`\"']", "", m[1])
        for tok in re.split(r"[,，\s]+", rhs):
            pat = tok.strip().replace("\\", "/")
            if pat:
                patterns.append(pat)
    return patterns


def classify_qa_tier(
    changed_files: list[str], diff_range: str, target_sha: str, is_l1: bool = False
) -> tuple[str, str, list[str]]:
    biz_files = [
        f.replace("\\", "/")
        for f in changed_files
        if f and not f.startswith("docs/") and not f.startswith("tests/") and CODE_EXT_RE.search(f)
    ]
    if not biz_files:
        return ("T0", "none", ["no business code changed (docs/styles/tests only)"])

    num_res = (
        run_git("diff", "--numstat", diff_range, "--", *biz_files)
        if diff_range
        else run_git("show", "--numstat", "--format=", target_sha, "--", *biz_files)
    )
    total_biz_lines = 0
    for line in num_res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            try:
                add_n = int(parts[0]) if parts[0].isdigit() else 0
                del_n = int(parts[1]) if parts[1].isdigit() else 0
                total_biz_lines += add_n + del_n
            except ValueError:
                pass

    reasons: list[str] = []
    crit_globs = extract_critical_paths_from_agents(target_sha)
    for f in biz_files:
        if any(fnmatch.fnmatch(f, pat) for pat in crit_globs):
            reasons.append(f"critical_paths:{f}")
        elif CRITICAL_PATH_KW_RE.search(f):
            reasons.append(f"path_kw:{f}")

    diff_res = (
        run_git("diff", "-U0", diff_range, "--", *biz_files)
        if diff_range
        else run_git("show", "-U0", "--format=", target_sha, "--", *biz_files)
    )
    for line in diff_res.stdout.splitlines():
        if line.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if line.startswith(("+", "-")):
            m = CRITICAL_DIFF_KW_RE.search(line[1:])
            if m:
                tag = f"diff_kw:{m.group(0)}"
                if tag not in reasons:
                    reasons.append(tag)

    if len(biz_files) > 4:
        reasons.append(f"biz_files={len(biz_files)}>4")
    if total_biz_lines > 300:
        reasons.append(f"biz_lines={total_biz_lines}>300")

    if reasons:
        return ("T2", "flash" if is_l1 else "inherit", reasons[:5])
    return ("T1", "flash_lite" if is_l1 else "flash", [f"biz_files={len(biz_files)},biz_lines={total_biz_lines}"])


def extract_test_cmd_from_agents() -> str:
    agents = pathlib.Path("AGENTS.md")
    if not agents.exists():
        return ""
    lines = agents.read_text(encoding="utf-8", errors="replace").splitlines()
    for pat in ("基础全量测试", "全量测试"):
        for line in lines:
            if pat in line:
                m = re.search(r"`([^`]+)`", line)
                if m:
                    return m.group(1).strip()
    return ""


def run_tests_cmd(explicit_cmd: str | None) -> int:
    cmd = explicit_cmd or extract_test_cmd_from_agents()
    if not cmd:
        print("[FAIL] No test command specified and none found in AGENTS.md (基础全量测试 / 全量测试).")
        return 1
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    t0 = time.monotonic()
    if sys.platform == "win32" and ("$env:" in cmd or ";" in cmd) and not cmd.lstrip().lower().startswith("powershell"):
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            text=True, encoding="utf-8", errors="replace", capture_output=True, env=env,
        )
    else:
        proc = subprocess.run(
            cmd, shell=True, text=True, encoding="utf-8", errors="replace", capture_output=True, env=env,
        )
    dt = time.monotonic() - t0
    if proc.returncode != 0:
        combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()
        print(f"[TESTS FAIL] {dt:.2f}s (exit {proc.returncode}) :: {cmd}")
        for line in combined[-40:]:
            print(line)
        return proc.returncode or 1

    print(f"[TESTS PASS] {dt:.2f}s ({cmd})")
    has_head = run_git("rev-parse", "--verify", "HEAD").returncode == 0
    if has_head:
        cdir = git_common_dir()
        tree_sha = run_git("rev-parse", "HEAD^{tree}").stdout.strip()
        head_sha = run_git("rev-parse", "HEAD").stdout.strip()
        head_subj = run_git("log", "-1", "--format=%s").stdout.strip()
        if tree_sha:
            append_unique(cdir / "wf_test_stamps", tree_sha, 50)
        code_fp = code_tree_fingerprint("HEAD")
        if code_fp:
            append_unique(cdir / "wf_test_stamps", code_fp, 50)
        if head_sha and not BYPASS_STAMP_RE.match(head_subj):
            append_unique(cdir / "wf_qa_queue", head_sha, 20)
    return 0


def audit_commits(role: str, base: str | None, unattended: bool, skip_stamp: bool, allow_dirty: bool, fails: list[str], warns: list[str]) -> None:
    if role == "qa":
        head_res = run_git("log", "-1", "--format=%H%x09%s")
        if head_res.returncode != 0 or "\t" not in head_res.stdout:
            fails.append("Failed to inspect HEAD commit.")
            return
        head_sha, head_subj = head_res.stdout.strip().split("\t", 1)
        if not head_subj.startswith("chore(qa):"):
            fails.append("QA HEAD commit subject must start with 'chore(qa):'.")
            return
        commits = [(head_sha, head_subj)]
        if base:
            log_res = run_git("log", "--format=%H%x09%s", f"{base}..HEAD")
            if log_res.returncode != 0:
                fails.append(f"Failed to list commits in {base}..HEAD: {log_res.stderr.strip()}")
                return
            commits = [tuple(line.split("\t", 1)) for line in log_res.stdout.splitlines() if "\t" in line]
        for sha, subj in commits:
            bad = [p for p in commit_files(sha) if not is_qa_allowed(p) or is_gate_self(p)]
            if bad:
                fails.append(f"QA commit {sha[:7]} ({subj}) modified disallowed files: {', '.join(bad)}")
        return

    head_subj = run_git("log", "-1", "--format=%s").stdout.strip()
    if head_subj.startswith("chore(qa):"):
        fails.append("HEAD commit starts with 'chore(qa):'; DEV cannot hand off a QA commit as HEAD.")
        return

    if not allow_dirty and not skip_stamp and not BYPASS_STAMP_RE.match(head_subj):
        stamps = read_list(git_common_dir() / "wf_test_stamps")
        if not has_valid_stamp("HEAD", stamps):
            fails.append("Missing green test stamp for current HEAD tree; run wf_gate --run-tests before handoff (or --skip-stamp for T1/docs-only).")

    anchor = base
    if not anchor:
        anc_res = run_git("log", "-E", "-n", "1", f"--grep={ANCHOR_RE}", "--format=%H")
        if anc_res.returncode == 0 and anc_res.stdout.strip():
            anchor = anc_res.stdout.strip()
    log_args = ["log", "--format=%H%x09%s"] + ([f"{anchor}..HEAD"] if anchor else [])
    log_res = run_git(*log_args)
    if log_res.returncode != 0:
        fails.append(f"Failed to list DEV commits: {log_res.stderr.strip()}")
        return
    infra_warned: set[str] = set()
    for line in log_res.stdout.splitlines():
        if "\t" not in line:
            continue
        sha, subj = line.split("\t", 1)
        files = commit_files(sha)
        if subj.startswith(("chore(init):", "chore(migrate):")):
            continue
        if subj.startswith("chore(qa):"):
            bad = [p for p in files if not is_qa_allowed(p) or is_gate_self(p)]
            if bad:
                fails.append(f"Spoofed QA commit {sha[:7]} touched non-QA files: {', '.join(bad)}")
            continue
        qa_touched = [p for p in files if is_qa_allowed(p)]
        if qa_touched:
            fails.append(f"DEV commit {sha[:7]} modified QA-locked files: {', '.join(qa_touched)}")
        self_touched = [p for p in files if is_gate_self(p)]
        if self_touched:
            fails.append(f"DEV commit {sha[:7]} modified wf_gate itself: {', '.join(self_touched)}")
        if unattended:
            prot = [p for p in files if p in UNATTENDED_LOCKED or TEST_INFRA_RE.search(p)]
            if prot:
                fails.append(f"Unattended DEV commit {sha[:7]} modified locked spec/infra: {', '.join(prot)}")
        else:
            infra_warned.update(p for p in files if TEST_INFRA_RE.search(p))
    if infra_warned:
        warns.append(f"DEV modified test infra ({', '.join(sorted(infra_warned))}); QA must inspect for weakened checks.")


def run_role_gate(role: str, base: str | None, allow_dirty: bool, unattended: bool, skip_stamp: bool) -> int:
    fails: list[str] = []
    warns: list[str] = []

    st = run_git("status", "--porcelain", "-z", "-uall")
    if st.returncode != 0:
        fails.append("Not inside a git repository or git status failed.")
    else:
        dirty = parse_dirty_paths(st.stdout)
        if dirty and not allow_dirty:
            fails.append("Dirty working tree detected; commit or stash changes before handoff.")
        elif dirty and allow_dirty:
            if role == "qa":
                bad = [p for p in dirty if not is_qa_allowed(p) or is_gate_self(p)]
                if bad:
                    fails.append(f"QA dirty files outside QA allowlist: {', '.join(bad)}")
            else:
                bad_qa = [p for p in dirty if is_qa_allowed(p)]
                bad_self = [p for p in dirty if is_gate_self(p)]
                if bad_qa:
                    fails.append(f"DEV dirty files touch QA-locked paths: {', '.join(bad_qa)}")
                if bad_self:
                    fails.append(f"DEV dirty files touch wf_gate itself: {', '.join(bad_self)}")
                if unattended:
                    prot = [p for p in dirty if p in UNATTENDED_LOCKED or TEST_INFRA_RE.search(p)]
                    if prot:
                        fails.append(f"Unattended DEV dirty files touch locked spec/infra: {', '.join(prot)}")

    agents = pathlib.Path("AGENTS.md")
    if not agents.exists():
        fails.append("AGENTS.md is missing.")
    elif not any("luoqi-workflow" in line for line in agents.read_text(encoding="utf-8", errors="replace").splitlines()[:5]):
        fails.append("AGENTS.md must bind 'luoqi-workflow' within its first 5 lines.")

    has_head = run_git("rev-parse", "--verify", "HEAD").returncode == 0
    if not has_head and role == "qa" and not allow_dirty:
        fails.append("No commits yet; QA must commit chore(qa): or pass --allow-dirty.")
    elif has_head and not (role == "qa" and allow_dirty):
        audit_commits(role, base, unattended, skip_stamp, allow_dirty, fails, warns)

    for rel, limit in SOFT_LIMITS.items():
        path = pathlib.Path(rel)
        if path.exists():
            text = path.read_text(encoding="utf-8", errors="replace")
            n = len(text.splitlines())
            if n > limit:
                warns.append(f"{rel} has {n} lines (soft cap {limit}); trim prose next round without dropping exact rules/thresholds.")
            if rel == "docs/SPEC.md" and DATED_HEADING_RE.search(text):
                warns.append("docs/SPEC.md contains dated headings; keep current state only via in-place overwrite.")

    for w in warns:
        print(f"[WARN] {w}")
    for f in fails:
        print(f"[FAIL] {f}")
    if fails:
        print(f"[RESULT] FAIL ({len(fails)} hard block(s), {len(warns)} warning(s))")
        return 1
    print(f"[PASS] Gate passed for role={role} ({len(warns)} warning(s))")
    return 0


def extract_md_section(text: str, prefix: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    in_sec = False
    for line in lines:
        if line.startswith("## "):
            if in_sec:
                break
            if line.startswith(prefix):
                in_sec = True
        if in_sec:
            out.append(line)
    return "\n".join(out).strip()


def slice_spec_for_changes(spec_text: str, changed_files: list[str]) -> str:
    sec1 = extract_md_section(spec_text, "## 一、")
    sec2 = extract_md_section(spec_text, "## 二、")
    sec3 = extract_md_section(spec_text, "## 三、")
    parts = [p for p in (sec1, sec2) if p]

    if sec3:
        code_files = [f for f in changed_files if f and not f.startswith("docs/")]
        basenames = {pathlib.Path(f).name.lower() for f in code_files}
        stems = {pathlib.Path(f).stem.lower() for f in code_files}
        table_lines = [ln for ln in sec3.splitlines() if ln.strip().startswith("|")]
        if len(table_lines) >= 2:
            header = table_lines[:2]
            matched: list[str] = []
            for row in table_lines[2:]:
                low = row.lower()
                if any(b in low for b in basenames) or any(len(s) >= 4 and s in low for s in stems):
                    matched.append(row)
            parts.append("## 三、命中模块规则与耦合索引\n" + "\n".join(header + (matched or ["| (no module table row matched) |"])))
    return "\n\n".join(parts) if parts else "(SPEC.md empty or non-standard headings)"


def prepare_qa_worktree(target_sha: str) -> tuple[pathlib.Path, str] | None:
    top_res = run_git("rev-parse", "--show-toplevel")
    if top_res.returncode != 0:
        return None
    top = pathlib.Path(top_res.stdout.strip()).resolve()
    short = target_sha[:7]
    qa_branch = f"qa/{short}"
    wt = top if (top.name.endswith("-qa") or "-qa-" in top.name) else (top.parent / f"{top.name}-qa")

    if wt == top:
        st = run_git("status", "--porcelain", cwd=wt)
        if not st.stdout.strip():
            run_git("checkout", "-B", qa_branch, target_sha, cwd=wt)
        return wt, qa_branch

    if wt.exists():
        st = run_git("status", "--porcelain", cwd=wt)
        if st.returncode == 0 and not st.stdout.strip():
            co = run_git("checkout", "-B", qa_branch, target_sha, cwd=wt)
            if co.returncode == 0:
                return wt, qa_branch
        wt = top.parent / f"{top.name}-qa-{short}"

    res = run_git("worktree", "add", "-B", qa_branch, str(wt), target_sha)
    if res.returncode != 0:
        print(f"[FAIL] Failed to prepare QA worktree {wt}: {res.stderr.strip()}")
        return None
    return wt, qa_branch


def pack_qa(explicit_target: str | None, no_worktree: bool) -> int:
    cdir = git_common_dir()
    queue = read_list(cdir / "wf_qa_queue")
    raw_target = explicit_target or (queue[-1] if queue else "HEAD")
    rev_res = run_git("rev-parse", "--verify", raw_target)
    if rev_res.returncode != 0:
        print(f"[FAIL] Invalid target revision: {raw_target}")
        return 1
    target_sha = rev_res.stdout.strip()
    short = target_sha[:7]

    wt_info: tuple[pathlib.Path, str] | None = None
    if not no_worktree:
        wt_info = prepare_qa_worktree(target_sha)
        if wt_info is None:
            return 1

    stamp = "VALID" if has_valid_stamp(target_sha, read_list(cdir / "wf_test_stamps")) else "MISSING"

    state_text = git_show_text(target_sha, "docs/STATE.md")
    base_sha = ""
    for line in state_text.splitlines():
        if "round_base_sha" in line:
            m = re.search(r"`([0-9a-f]{7,40})`", line)
            if m:
                base_sha = m.group(1)
                break
    if not base_sha:
        anc = run_git("log", "-E", "-n", "1", f"--grep={ANCHOR_RE}", "--format=%H", target_sha)
        if anc.returncode == 0 and anc.stdout.strip():
            base_sha = anc.stdout.strip()

    diff_range = f"{base_sha}..{target_sha}" if base_sha and base_sha != target_sha else ""
    last_qa_sha = ""
    if diff_range:
        qa_res = run_git("log", "-n", "1", "--grep=^chore(qa):", "--format=%H", diff_range)
        if qa_res.returncode == 0 and qa_res.stdout.strip():
            last_qa_sha = qa_res.stdout.strip()

    report_text = git_show_text(target_sha, "docs/QA_REPORT.md")
    has_active_issues = bool(re.search(r"(\*\*B-\d+|###\s*\[D-\d+)", report_text))

    changed_files = (
        [p for p in run_git("diff", "--name-only", diff_range).stdout.splitlines() if p.strip()]
        if diff_range
        else commit_files(target_sha)
    )
    is_l1 = bool(last_qa_sha and has_active_issues and last_qa_sha != target_sha)
    tier, suggested_model, tier_reasons = classify_qa_tier(changed_files, diff_range, target_sha, is_l1=is_l1)

    if wt_info:
        print(f"QA_WORKTREE={wt_info[0]}")
        print(f"QA_BRANCH={wt_info[1]}")

    if is_l1:
        print(f"MODE=L1_DELTA | TARGET={short} | BASE={last_qa_sha[:7]} | STAMP={stamp}")
        print(f"QA_TIER={tier} | SUGGESTED_MODEL={suggested_model} | REASONS={'; '.join(tier_reasons)}")
        print("=== PREVIOUS QA ISSUES ===")
        for sec in ("## 一、", "## 二、"):
            txt = extract_md_section(report_text, sec)
            if txt:
                print(txt)
        print("=== INCREMENTAL DIFF (-U5) ===")
        diff_lines = run_git("diff", "-U5", f"{last_qa_sha}..{target_sha}").stdout.splitlines()
        if len(diff_lines) > 200:
            print("\n".join(diff_lines[:200]))
            print(f"... (truncated {len(diff_lines) - 200} lines)")
        else:
            print("\n".join(diff_lines))
        print("=== QA REGRESSION FILES ===")
        reg = run_git("ls-tree", "-r", "--name-only", target_sha, "--", "tests/qa_regression/")
        print(reg.stdout.strip() or "(none)")
        return 0

    print(f"MODE=L2_HANDOFF | TARGET={short} | BASE={base_sha[:7] if base_sha else 'ROOT'} | STAMP={stamp}")
    print(f"QA_TIER={tier} | SUGGESTED_MODEL={suggested_model} | REASONS={'; '.join(tier_reasons)}")
    print("=== HANDOFF (STATE.md) ===")
    print(state_text.strip() or "(STATE.md missing)")
    print("\n=== SPEC SLICE ===")
    print(slice_spec_for_changes(git_show_text(target_sha, "docs/SPEC.md"), changed_files))
    if tier == "T0":
        print("\n[FAST-TRACK] QA_TIER=T0 (no business code changed); independent QA subagent is exempt.")
    elif tier == "T1":
        print("\n=== T1 LIGHTWEIGHT QA CONTRACT (1+1+1) ===")
        for item in T1_CONTRACT:
            print(item)
    else:
        print("\n=== L2 CHAOS CHECKLIST ===")
        for item in L2_CHAOS_CHECKLIST:
            print(item)
    code_changed = [f for f in changed_files if not f.startswith("docs/")]
    ue_hit = any(UE_EXT_RE.search(f) for f in code_changed)
    if not ue_hit and code_changed:
        diff_txt = run_git("diff", "-U0", diff_range, "--", *code_changed).stdout if diff_range else run_git("show", "--format=", target_sha, "--", *code_changed).stdout
        ue_hit = bool(UE_DIFF_RE.search(diff_txt))
    if ue_hit and tier != "T0":
        print("\n=== L2 UE ANXIETY PROBE (4-ITEM) ===")
        for item in L2_UE_CHECKLIST:
            print(item)
    print("\n=== DIFF STAT ===")
    if diff_range:
        print(run_git("diff", "--stat", diff_range).stdout.strip() or "(no diff)")
    else:
        print("\n".join(changed_files) or "(empty)")
    return 0


def sync_qa() -> int:
    st = run_git("status", "--porcelain")
    if st.returncode != 0 or st.stdout.strip():
        print("[FAIL] Working tree must be clean before --sync-qa.")
        return 1

    refs_res = run_git("for-each-ref", "--sort=committerdate", "--format=%(refname:short)", "refs/heads/qa/")
    branches = [b.strip() for b in refs_res.stdout.splitlines() if b.strip()]
    if not branches:
        print("[PASS] No pending qa/* branches to sync.")
        return 0

    wt_lines = run_git("worktree", "list", "--porcelain").stdout.splitlines()
    branch_wt: dict[str, str] = {}
    cur_wt = ""
    for ln in wt_lines:
        if ln.startswith("worktree "):
            cur_wt = ln[9:].strip()
        elif ln.startswith("branch refs/heads/") and cur_wt:
            branch_wt[ln[18:].strip()] = cur_wt

    cdir = git_common_dir()
    queue = read_list(cdir / "wf_qa_queue")
    synced: list[str] = []

    for br in branches:
        tip = run_git("log", "-1", "--format=%H%x09%s", br)
        if tip.returncode != 0 or "\t" not in tip.stdout:
            continue
        sha, subj = tip.stdout.strip().split("\t", 1)
        if not subj.startswith("chore(qa):"):
            continue
        if run_git("merge-base", "--is-ancestor", sha, "HEAD").returncode == 0:
            continue
        bad = [p for p in commit_files(sha) if not is_qa_allowed(p) or is_gate_self(p)]
        if bad:
            print(f"[FAIL] QA branch {br} ({sha[:7]}) touched disallowed files: {', '.join(bad)}")
            return 1
        cp = run_git("cherry-pick", "-X", "theirs", sha)
        if cp.returncode != 0:
            run_git("cherry-pick", "--abort")
            print(f"[FAIL] Cherry-pick failed for {br} ({sha[:7]}): {cp.stderr.strip()}")
            return 1
        synced.append(f"{br}({sha[:7]})")
        short = br.split("/", 1)[-1]
        queue = [q for q in queue if not q.startswith(short)]
        if br in branch_wt:
            run_git("checkout", "--detach", "HEAD", cwd=branch_wt[br])
        run_git("branch", "-D", br)

    write_list_cap(cdir / "wf_qa_queue", queue, 20)
    if not synced:
        print("[PASS] No unmerged chore(qa): branches found.")
        return 0
    print(f"[PASS] Synced QA branches: {', '.join(synced)}")
    rep = pathlib.Path("docs/QA_REPORT.md")
    if rep.exists():
        for line in rep.read_text(encoding="utf-8", errors="replace").splitlines():
            if "综合结论" in line:
                print(line.strip())
                break
    return 0


def run_pre_deploy() -> int:
    fails: list[str] = []

    st = run_git("status", "--porcelain", "-z", "-uall")
    if st.returncode != 0:
        fails.append("Not inside a git repository or git status failed.")
    elif parse_dirty_paths(st.stdout):
        fails.append("Working tree is dirty; commit or stash all changes before deploy.")

    cdir = git_common_dir()
    queue = read_list(cdir / "wf_qa_queue")
    if queue:
        fails.append(f"Pending QA queue not drained ({len(queue)} entry/entries); sync or clear wf_qa_queue first.")

    refs_res = run_git("for-each-ref", "--format=%(refname:short)", "refs/heads/qa/")
    unmerged_qa: list[str] = []
    for br in [b.strip() for b in refs_res.stdout.splitlines() if b.strip()]:
        tip_res = run_git("rev-parse", "--verify", br)
        if tip_res.returncode == 0:
            tip = tip_res.stdout.strip()
            if run_git("merge-base", "--is-ancestor", tip, "HEAD").returncode != 0:
                unmerged_qa.append(br)
    if unmerged_qa:
        fails.append(f"Unmerged qa/* branch(es) exist ({', '.join(unmerged_qa)}); run wf_gate --sync-qa first.")

    stamps = read_list(cdir / "wf_test_stamps")
    if not has_valid_stamp("HEAD", stamps):
        fails.append("Missing valid green test stamp for HEAD (or its code tree); run wf_gate --run-tests before deploy.")

    rep = pathlib.Path("docs/QA_REPORT.md")
    if rep.exists():
        rep_text = rep.read_text(encoding="utf-8", errors="replace")
        verdict_line = next((ln for ln in rep_text.splitlines() if "综合结论" in ln), "")
        if "🔴" in verdict_line or "🟡" in verdict_line:
            fails.append(f"QA_REPORT.md verdict is not green: {verdict_line.strip()}")
        sec2 = extract_md_section(rep_text, "## 二、")
        if re.search(r"\*\*B-\d+", sec2):
            fails.append("QA_REPORT.md still has unresolved B-xx bugs in section II.")
        sec1 = extract_md_section(rep_text, "## 一、")
        if "<待批示>" in sec1:
            fails.append("QA_REPORT.md still has pending <待批示> decisions in section I.")

    for f in fails:
        print(f"[FAIL] {f}")
    if fails:
        print(f"[RESULT] PRE-DEPLOY BLOCKED ({len(fails)} issue(s))")
        return 1
    print("[PASS] Pre-deploy gate passed.")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="luoqi-workflow deterministic gate & one-pack handoff")
    parser.add_argument("--role", choices=["dev", "qa"])
    parser.add_argument("--base", help="Explicit base commit SHA for commit audit")
    parser.add_argument("--allow-dirty", action="store_true", help="Validate dirty files instead of blocking")
    parser.add_argument("--unattended", action="store_true", help="Lock SPEC.md, AGENTS.md, and test infra")
    parser.add_argument("--skip-stamp", action="store_true", help="Skip green test stamp check (T1/docs-only handoff)")
    parser.add_argument("--run-tests", action="store_true", help="Run base tests silently, stamp tree, queue HEAD")
    parser.add_argument("--cmd", help="Explicit test command for --run-tests")
    parser.add_argument("--no-gate", action="store_true", help="Skip --role dev gate after --run-tests")
    parser.add_argument("--pack-qa", action="store_true", help="Prepare QA worktree and print self-contained handoff pack")
    parser.add_argument("--target", help="Target commit SHA for --pack-qa")
    parser.add_argument("--no-worktree", action="store_true", help="Print pack without touching worktrees")
    parser.add_argument("--sync-qa", action="store_true", help="Cherry-pick completed qa/* branches into HEAD")
    parser.add_argument("--pre-deploy", action="store_true", help="Enforce pre-deploy safety checks")
    args = parser.parse_args()

    if args.run_tests:
        rc = run_tests_cmd(args.cmd)
        if rc != 0 or args.no_gate:
            return rc
        return run_role_gate(args.role or "dev", args.base, args.allow_dirty, args.unattended, args.skip_stamp)
    if args.pack_qa:
        return pack_qa(args.target, args.no_worktree)
    if args.sync_qa:
        return sync_qa()
    if args.pre_deploy:
        return run_pre_deploy()
    if not args.role:
        parser.error("Must specify --role dev|qa or one of --run-tests / --pack-qa / --sync-qa / --pre-deploy")
    return run_role_gate(args.role, args.base, args.allow_dirty, args.unattended, args.skip_stamp)


if __name__ == "__main__":
    raise SystemExit(main())
