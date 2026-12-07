#!/usr/bin/env node
/** Deterministic workflow gate, test stamp pool, one-pack QA packager & syncer for luoqi-workflow. */

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const SOFT_LIMITS = {
  'AGENTS.md': 60,
  'docs/SPEC.md': 300,
  'docs/STATE.md': 60,
  'docs/QA_REPORT.md': 65,
};
const UNATTENDED_LOCKED = new Set(['docs/SPEC.md', 'AGENTS.md']);
const GATE_SELF_RE = /^scripts\/wf_gate\.[^/]+$/;
const TEST_INFRA_RE =
  /(^|\/)(conftest\.py|run_tests\.[^/]+|pytest\.ini|vitest\.config\.[^/]+|jest\.config\.[^/]+|pyproject\.toml|package\.json)$/;
const DATED_HEADING_RE = /^#+\s*20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}/m;
const ANCHOR_RE = '^chore\\((init|migrate|plan)\\):';
const BYPASS_STAMP_RE = /^chore\((init|migrate|plan|qa)\):/;
const UE_EXT_RE = /\.(html|js|mjs|cjs|ts|jsx|tsx)$/i;
const UE_DIFF_RE = /(fetch\(|["']?status["']?\s*[=:]\s*[45]\d\d|HTTPException|send_error|argparse|confirm\(|modal|toast|loading)/i;

const L2_CHAOS_CHECKLIST = [
  '1. Oracle 真值对账：对核心计算/统计/导出，用独立脚本直接算样本真值对比输出（禁只看自洽）。',
  '2. 边界与注入：0行/空值/null vs 0/`>15`位长ID防转float64精度丢失/`</script>` HTML注入/路径空格中文。',
  '3. 竞态与状态隔离：连点幂等/只读浅拷贝防跨请求串台/双用户并发防全局缓存或临时文件污染。',
  '4. 契约与成本护栏：`413/504`分块或异步化、色板登记校验、查看/导出绝对 0 次外部付费 API 调用。',
];

const L2_UE_CHECKLIST = [
  '1. 等待焦虑：异步/耗时操作有无 loading/禁用态及人话失败重试出口？（STATE 已声明全局拦截器接管则免重复报错）',
  '2. 丢失焦虑：编辑态有无保存状态、不可逆删除/覆盖有无二次确认？',
  '3. 迷失焦虑：筛选/只读/0结果空态是否可见当前状态与恢复出口（禁白屏）？',
  '4. 操作摩擦：禁裸露底层码/堆栈（如 rid/423），弹窗支持 ESC/外点关闭，局部刷新保滚动位置；仅4类硬伤（卡死无出口/静默失败/误删无确认/底层码裸露）入 B-xx [UE]，余项进 D-xx；L2 矩阵标「🔍 静态过审（待 L3 实机）」。',
];

const runGit = (args, cwd) =>
  spawnSync('git', ['-c', 'core.quotepath=false', ...args], {
    cwd,
    encoding: 'utf8',
    maxBuffer: 10 * 1024 * 1024,
  });

function gitCommonDir() {
  const res = runGit(['rev-parse', '--git-common-dir']);
  if (res.status !== 0) throw new Error('Not inside a git repository.');
  const raw = (res.stdout || '').trim();
  return path.isAbsolute(raw) ? raw : path.resolve(process.cwd(), raw);
}

const readList = (file) =>
  fs.existsSync(file)
    ? fs.readFileSync(file, 'utf8').split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
    : [];

function writeListCap(file, items, cap) {
  const seen = [];
  for (const it of items) if (it && !seen.includes(it)) seen.push(it);
  const sliced = seen.length > cap ? seen.slice(seen.length - cap) : seen;
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, sliced.join('\n') + (sliced.length ? '\n' : ''), 'utf8');
}

function appendUnique(file, val, cap) {
  const items = readList(file).filter((x) => x !== val);
  items.push(val);
  writeListCap(file, items, cap);
}

const isQaAllowed = (p) => p === 'docs/QA_REPORT.md' || p.startsWith('tests/qa_regression/');
const isGateSelf = (p) => GATE_SELF_RE.test(p);

function parseDirtyPaths(porcelainZ) {
  const tokens = porcelainZ.split('\0');
  const paths = [];
  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (!tok) continue;
    const xy = tok.slice(0, 2);
    paths.push(tok.slice(3).replace(/\\/g, '/'));
    if (xy.includes('R') || xy.includes('C')) {
      i += 1;
      if (i < tokens.length && tokens[i]) paths.push(tokens[i].replace(/\\/g, '/'));
    }
  }
  return paths;
}

function commitFiles(sha) {
  const res = runGit(['diff-tree', '--no-commit-id', '--name-only', '-r', '--root', '-z', sha]);
  if (res.status !== 0) return [];
  return (res.stdout || '').split('\0').filter(Boolean).map((p) => p.replace(/\\/g, '/'));
}

const gitShowText = (rev, rel) => {
  const res = runGit(['show', `${rev}:${rel}`]);
  return res.status === 0 ? res.stdout || '' : '';
};

function extractTestCmdFromAgents() {
  if (!fs.existsSync('AGENTS.md')) return '';
  const lines = fs.readFileSync('AGENTS.md', 'utf8').split(/\r?\n/);
  for (const pat of ['基础全量测试', '全量测试']) {
    for (const line of lines) {
      if (line.includes(pat)) {
        const m = line.match(/`([^`]+)`/);
        if (m) return m[1].trim();
      }
    }
  }
  return '';
}

function runTestsCmd(explicitCmd) {
  const cmd = explicitCmd || extractTestCmdFromAgents();
  if (!cmd) {
    console.log('[FAIL] No test command specified and none found in AGENTS.md (基础全量测试 / 全量测试).');
    return 1;
  }
  const env = { PYTHONIOENCODING: 'utf-8', ...process.env };
  const t0 = Date.now();
  const usePwsh =
    process.platform === 'win32' &&
    (cmd.includes('$env:') || cmd.includes(';')) &&
    !cmd.trimStart().toLowerCase().startsWith('powershell');
  const proc = usePwsh
    ? spawnSync('powershell', ['-NoProfile', '-Command', cmd], { encoding: 'utf8', env, maxBuffer: 10 * 1024 * 1024 })
    : spawnSync(cmd, { shell: true, encoding: 'utf8', env, maxBuffer: 10 * 1024 * 1024 });
  const dt = ((Date.now() - t0) / 1000).toFixed(2);
  if (proc.status !== 0) {
    const lines = `${proc.stdout || ''}\n${proc.stderr || ''}`.trim().split(/\r?\n/);
    console.log(`[TESTS FAIL] ${dt}s (exit ${proc.status ?? 1}) :: ${cmd}`);
    for (const ln of lines.slice(-40)) console.log(ln);
    return proc.status || 1;
  }
  console.log(`[TESTS PASS] ${dt}s (${cmd})`);
  if (runGit(['rev-parse', '--verify', 'HEAD']).status === 0) {
    const cdir = gitCommonDir();
    const treeSha = (runGit(['rev-parse', 'HEAD^{tree}']).stdout || '').trim();
    const headSha = (runGit(['rev-parse', 'HEAD']).stdout || '').trim();
    const headSubj = (runGit(['log', '-1', '--format=%s']).stdout || '').trim();
    if (treeSha) appendUnique(path.join(cdir, 'wf_test_stamps'), treeSha, 50);
    if (headSha && !BYPASS_STAMP_RE.test(headSubj)) appendUnique(path.join(cdir, 'wf_qa_queue'), headSha, 20);
  }
  return 0;
}

function auditCommits(role, base, unattended, skipStamp, allowDirty, fails, warns) {
  if (role === 'qa') {
    const headRes = runGit(['log', '-1', '--format=%H\t%s']);
    if (headRes.status !== 0 || !(headRes.stdout || '').includes('\t')) {
      fails.push('Failed to inspect HEAD commit.');
      return;
    }
    const [headSha, headSubj] = headRes.stdout.trim().split('\t');
    if (!headSubj.startsWith('chore(qa):')) {
      fails.push("QA HEAD commit subject must start with 'chore(qa):'.");
      return;
    }
    let commits = [[headSha, headSubj]];
    if (base) {
      const logRes = runGit(['log', '--format=%H\t%s', `${base}..HEAD`]);
      if (logRes.status !== 0) {
        fails.push(`Failed to list commits in ${base}..HEAD: ${(logRes.stderr || '').trim()}`);
        return;
      }
      commits = (logRes.stdout || '').split(/\r?\n/).filter((l) => l.includes('\t')).map((l) => l.split('\t'));
    }
    for (const [sha, subj] of commits) {
      const bad = commitFiles(sha).filter((p) => !isQaAllowed(p) || isGateSelf(p));
      if (bad.length) fails.push(`QA commit ${sha.slice(0, 7)} (${subj}) modified disallowed files: ${bad.join(', ')}`);
    }
    return;
  }

  const headSubj = (runGit(['log', '-1', '--format=%s']).stdout || '').trim();
  if (headSubj.startsWith('chore(qa):')) {
    fails.push("HEAD commit starts with 'chore(qa):'; DEV cannot hand off a QA commit as HEAD.");
    return;
  }
  if (!allowDirty && !skipStamp && !BYPASS_STAMP_RE.test(headSubj)) {
    const treeSha = (runGit(['rev-parse', 'HEAD^{tree}']).stdout || '').trim();
    const stamps = readList(path.join(gitCommonDir(), 'wf_test_stamps'));
    if (!stamps.includes(treeSha)) {
      fails.push('Missing green test stamp for current HEAD tree; run wf_gate --run-tests before handoff (or --skip-stamp for docs-only).');
    }
  }
  let anchor = base;
  if (!anchor) {
    const ancRes = runGit(['log', '-E', '-n', '1', `--grep=${ANCHOR_RE}`, '--format=%H']);
    if (ancRes.status === 0 && (ancRes.stdout || '').trim()) anchor = ancRes.stdout.trim();
  }
  const logRes = runGit(['log', '--format=%H\t%s', ...(anchor ? [`${anchor}..HEAD`] : [])]);
  if (logRes.status !== 0) {
    fails.push(`Failed to list DEV commits: ${(logRes.stderr || '').trim()}`);
    return;
  }
  const infraWarned = new Set();
  for (const line of (logRes.stdout || '').split(/\r?\n/)) {
    if (!line.includes('\t')) continue;
    const idx = line.indexOf('\t');
    const sha = line.slice(0, idx);
    const subj = line.slice(idx + 1);
    const files = commitFiles(sha);
    if (subj.startsWith('chore(init):') || subj.startsWith('chore(migrate):')) continue;
    if (subj.startsWith('chore(qa):')) {
      const bad = files.filter((p) => !isQaAllowed(p) || isGateSelf(p));
      if (bad.length) fails.push(`Spoofed QA commit ${sha.slice(0, 7)} touched non-QA files: ${bad.join(', ')}`);
      continue;
    }
    const qaTouched = files.filter(isQaAllowed);
    if (qaTouched.length) fails.push(`DEV commit ${sha.slice(0, 7)} modified QA-locked files: ${qaTouched.join(', ')}`);
    const selfTouched = files.filter(isGateSelf);
    if (selfTouched.length) fails.push(`DEV commit ${sha.slice(0, 7)} modified wf_gate itself: ${selfTouched.join(', ')}`);
    if (unattended) {
      const prot = files.filter((p) => UNATTENDED_LOCKED.has(p) || TEST_INFRA_RE.test(p));
      if (prot.length) fails.push(`Unattended DEV commit ${sha.slice(0, 7)} modified locked spec/infra: ${prot.join(', ')}`);
    } else {
      for (const p of files) if (TEST_INFRA_RE.test(p)) infraWarned.add(p);
    }
  }
  if (infraWarned.size) {
    warns.push(`DEV modified test infra (${[...infraWarned].sort().join(', ')}); QA must inspect for weakened checks.`);
  }
}

function runRoleGate(role, base, allowDirty, unattended, skipStamp) {
  const fails = [];
  const warns = [];
  const st = runGit(['status', '--porcelain', '-z', '-uall']);
  if (st.status !== 0) {
    fails.push('Not inside a git repository or git status failed.');
  } else {
    const dirty = parseDirtyPaths(st.stdout || '');
    if (dirty.length && !allowDirty) {
      fails.push('Dirty working tree detected; commit or stash changes before handoff.');
    } else if (dirty.length && allowDirty) {
      if (role === 'qa') {
        const bad = dirty.filter((p) => !isQaAllowed(p) || isGateSelf(p));
        if (bad.length) fails.push(`QA dirty files outside QA allowlist: ${bad.join(', ')}`);
      } else {
        const badQa = dirty.filter(isQaAllowed);
        const badSelf = dirty.filter(isGateSelf);
        if (badQa.length) fails.push(`DEV dirty files touch QA-locked paths: ${badQa.join(', ')}`);
        if (badSelf) { /* noop */ }
        if (badSelf.length) fails.push(`DEV dirty files touch wf_gate itself: ${badSelf.join(', ')}`);
        if (unattended) {
          const prot = dirty.filter((p) => UNATTENDED_LOCKED.has(p) || TEST_INFRA_RE.test(p));
          if (prot.length) fails.push(`Unattended DEV dirty files touch locked spec/infra: ${prot.join(', ')}`);
        }
      }
    }
  }

  if (!fs.existsSync('AGENTS.md')) {
    fails.push('AGENTS.md is missing.');
  } else {
    const head5 = fs.readFileSync('AGENTS.md', 'utf8').split(/\r?\n/).slice(0, 5);
    if (!head5.some((l) => l.includes('luoqi-workflow'))) {
      fails.push("AGENTS.md must bind 'luoqi-workflow' within its first 5 lines.");
    }
  }

  const hasHead = runGit(['rev-parse', '--verify', 'HEAD']).status === 0;
  if (!hasHead && role === 'qa' && !allowDirty) {
    fails.push('No commits yet; QA must commit chore(qa): or pass --allow-dirty.');
  } else if (hasHead && !(role === 'qa' && allowDirty)) {
    auditCommits(role, base, unattended, skipStamp, allowDirty, fails, warns);
  }

  for (const [rel, limit] of Object.entries(SOFT_LIMITS)) {
    if (fs.existsSync(rel)) {
      const text = fs.readFileSync(rel, 'utf8');
      const n = text === '' ? 0 : text.split(/\r?\n/).length;
      if (n > limit) {
        warns.push(`${rel} has ${n} lines (soft cap ${limit}); trim prose next round without dropping exact rules/thresholds.`);
      }
      if (rel === 'docs/SPEC.md' && DATED_HEADING_RE.test(text)) {
        warns.push('docs/SPEC.md contains dated headings; keep current state only via in-place overwrite.');
      }
    }
  }

  for (const w of warns) console.log(`[WARN] ${w}`);
  for (const f of fails) console.log(`[FAIL] ${f}`);
  if (fails.length) {
    console.log(`[RESULT] FAIL (${fails.length} hard block(s), ${warns.length} warning(s))`);
    return 1;
  }
  console.log(`[PASS] Gate passed for role=${role} (${warns.length} warning(s))`);
  return 0;
}

function extractMdSection(text, prefix) {
  const out = [];
  let inSec = false;
  for (const line of text.split(/\r?\n/)) {
    if (line.startsWith('## ')) {
      if (inSec) break;
      if (line.startsWith(prefix)) inSec = true;
    }
    if (inSec) out.push(line);
  }
  return out.join('\n').trim();
}

function sliceSpecForChanges(specText, changedFiles) {
  const parts = ['## 一、', '## 二、'].map((p) => extractMdSection(specText, p)).filter(Boolean);
  const sec3 = extractMdSection(specText, '## 三、');
  if (sec3) {
    const codeFiles = changedFiles.filter((f) => f && !f.startsWith('docs/'));
    const basenames = new Set(codeFiles.map((f) => path.basename(f).toLowerCase()));
    const stems = new Set(codeFiles.map((f) => path.parse(f).name.toLowerCase()));
    const tableLines = sec3.split(/\r?\n/).filter((ln) => ln.trim().startsWith('|'));
    if (tableLines.length >= 2) {
      const header = tableLines.slice(0, 2);
      const matched = tableLines.slice(2).filter((row) => {
        const low = row.toLowerCase();
        for (const b of basenames) if (low.includes(b)) return true;
        for (const s of stems) if (s.length >= 4 && low.includes(s)) return true;
        return false;
      });
      parts.push('## 三、命中模块规则与耦合索引\n' + [...header, ...(matched.length ? matched : ['| (no module table row matched) |'])].join('\n'));
    }
  }
  return parts.length ? parts.join('\n\n') : '(SPEC.md empty or non-standard headings)';
}

function prepareQaWorktree(targetSha) {
  const topRes = runGit(['rev-parse', '--show-toplevel']);
  if (topRes.status !== 0) return null;
  const top = path.resolve((topRes.stdout || '').trim());
  const baseName = path.basename(top);
  const short = targetSha.slice(0, 7);
  const qaBranch = `qa/${short}`;
  let wt = baseName.endsWith('-qa') || baseName.includes('-qa-') ? top : path.join(path.dirname(top), `${baseName}-qa`);

  if (wt === top) {
    const st = runGit(['status', '--porcelain'], wt);
    if (!(st.stdout || '').trim()) runGit(['checkout', '-B', qaBranch, targetSha], wt);
    return [wt, qaBranch];
  }
  if (fs.existsSync(wt)) {
    const st = runGit(['status', '--porcelain'], wt);
    if (st.status === 0 && !(st.stdout || '').trim()) {
      if (runGit(['checkout', '-B', qaBranch, targetSha], wt).status === 0) return [wt, qaBranch];
    }
    wt = path.join(path.dirname(top), `${baseName}-qa-${short}`);
  }
  const res = runGit(['worktree', 'add', '-B', qaBranch, wt, targetSha]);
  if (res.status !== 0) {
    console.log(`[FAIL] Failed to prepare QA worktree ${wt}: ${(res.stderr || '').trim()}`);
    return null;
  }
  return [wt, qaBranch];
}

function packQa(explicitTarget, noWorktree) {
  const cdir = gitCommonDir();
  const queue = readList(path.join(cdir, 'wf_qa_queue'));
  const rawTarget = explicitTarget || (queue.length ? queue[queue.length - 1] : 'HEAD');
  const revRes = runGit(['rev-parse', '--verify', rawTarget]);
  if (revRes.status !== 0) {
    console.log(`[FAIL] Invalid target revision: ${rawTarget}`);
    return 1;
  }
  const targetSha = (revRes.stdout || '').trim();
  const short = targetSha.slice(0, 7);

  let wtInfo = null;
  if (!noWorktree) {
    wtInfo = prepareQaWorktree(targetSha);
    if (!wtInfo) return 1;
  }
  const treeSha = (runGit(['rev-parse', `${targetSha}^{tree}`]).stdout || '').trim();
  const stamp = readList(path.join(cdir, 'wf_test_stamps')).includes(treeSha) ? 'VALID' : 'MISSING';
  const stateText = gitShowText(targetSha, 'docs/STATE.md');
  let baseSha = '';
  for (const line of stateText.split(/\r?\n/)) {
    if (line.includes('round_base_sha')) {
      const m = line.match(/`([0-9a-f]{7,40})`/);
      if (m) { baseSha = m[1]; break; }
    }
  }
  if (!baseSha) {
    const anc = runGit(['log', '-E', '-n', '1', `--grep=${ANCHOR_RE}`, '--format=%H', targetSha]);
    if (anc.status === 0 && (anc.stdout || '').trim()) baseSha = anc.stdout.trim();
  }
  const diffRange = baseSha && baseSha !== targetSha ? `${baseSha}..${targetSha}` : '';
  let lastQaSha = '';
  if (diffRange) {
    const qaRes = runGit(['log', '-n', '1', '--grep=^chore(qa):', '--format=%H', diffRange]);
    if (qaRes.status === 0 && (qaRes.stdout || '').trim()) lastQaSha = qaRes.stdout.trim();
  }
  const reportText = gitShowText(targetSha, 'docs/QA_REPORT.md');
  const hasActiveIssues = /(\*\*B-\d+|###\s*\[D-\d+)/.test(reportText);

  if (wtInfo) {
    console.log(`QA_WORKTREE=${wtInfo[0]}`);
    console.log(`QA_BRANCH=${wtInfo[1]}`);
  }
  if (lastQaSha && hasActiveIssues && lastQaSha !== targetSha) {
    console.log(`MODE=L1_DELTA | TARGET=${short} | BASE=${lastQaSha.slice(0, 7)} | STAMP=${stamp}`);
    console.log('=== PREVIOUS QA ISSUES ===');
    for (const sec of ['## 一、', '## 二、']) {
      const txt = extractMdSection(reportText, sec);
      if (txt) console.log(txt);
    }
    console.log('=== INCREMENTAL DIFF (-U5) ===');
    const diffLines = (runGit(['diff', '-U5', `${lastQaSha}..${targetSha}`]).stdout || '').split(/\r?\n/);
    if (diffLines.length > 200) {
      console.log(diffLines.slice(0, 200).join('\n'));
      console.log(`... (truncated ${diffLines.length - 200} lines)`);
    } else {
      console.log(diffLines.join('\n'));
    }
    console.log('=== QA REGRESSION FILES ===');
    const reg = runGit(['ls-tree', '-r', '--name-only', targetSha, '--', 'tests/qa_regression/']);
    console.log((reg.stdout || '').trim() || '(none)');
    return 0;
  }

  const changedFiles = diffRange
    ? (runGit(['diff', '--name-only', diffRange]).stdout || '').split(/\r?\n/).filter((p) => p.trim())
    : commitFiles(targetSha);
  console.log(`MODE=L2_HANDOFF | TARGET=${short} | BASE=${baseSha ? baseSha.slice(0, 7) : 'ROOT'} | STAMP=${stamp}`);
  console.log('=== HANDOFF (STATE.md) ===');
  console.log(stateText.trim() || '(STATE.md missing)');
  console.log('\n=== SPEC SLICE ===');
  console.log(sliceSpecForChanges(gitShowText(targetSha, 'docs/SPEC.md'), changedFiles));
  console.log('\n=== L2 CHAOS CHECKLIST ===');
  for (const item of L2_CHAOS_CHECKLIST) console.log(item);
  const codeChanged = changedFiles.filter((f) => !f.startsWith('docs/'));
  let ueHit = codeChanged.some((f) => UE_EXT_RE.test(f));
  if (!ueHit && codeChanged.length) {
    const diffTxt = diffRange
      ? (runGit(['diff', '-U0', diffRange, '--', ...codeChanged]).stdout || '')
      : (runGit(['show', '--format=', targetSha, '--', ...codeChanged]).stdout || '');
    ueHit = UE_DIFF_RE.test(diffTxt);
  }
  if (ueHit) {
    console.log('\n=== L2 UE ANXIETY PROBE (4-ITEM) ===');
    for (const item of L2_UE_CHECKLIST) console.log(item);
  }
  console.log('\n=== DIFF STAT ===');
  console.log(diffRange ? (runGit(['diff', '--stat', diffRange]).stdout || '').trim() || '(no diff)' : changedFiles.join('\n') || '(empty)');
  return 0;
}

function syncQa() {
  const st = runGit(['status', '--porcelain']);
  if (st.status !== 0 || (st.stdout || '').trim()) {
    console.log('[FAIL] Working tree must be clean before --sync-qa.');
    return 1;
  }
  const refsRes = runGit(['for-each-ref', '--sort=committerdate', '--format=%(refname:short)', 'refs/heads/qa/']);
  const branches = (refsRes.stdout || '').split(/\r?\n/).map((b) => b.trim()).filter(Boolean);
  if (!branches.length) {
    console.log('[PASS] No pending qa/* branches to sync.');
    return 0;
  }
  const branchWt = {};
  let curWt = '';
  for (const ln of (runGit(['worktree', 'list', '--porcelain']).stdout || '').split(/\r?\n/)) {
    if (ln.startsWith('worktree ')) curWt = ln.slice(9).trim();
    else if (ln.startsWith('branch refs/heads/') && curWt) branchWt[ln.slice(18).trim()] = curWt;
  }
  const cdir = gitCommonDir();
  let queue = readList(path.join(cdir, 'wf_qa_queue'));
  const synced = [];
  for (const br of branches) {
    const tip = runGit(['log', '-1', '--format=%H\t%s', br]);
    if (tip.status !== 0 || !(tip.stdout || '').includes('\t')) continue;
    const [sha, subj] = tip.stdout.trim().split('\t');
    if (!subj.startsWith('chore(qa):')) continue;
    if (runGit(['merge-base', '--is-ancestor', sha, 'HEAD']).status === 0) continue;
    const bad = commitFiles(sha).filter((p) => !isQaAllowed(p) || isGateSelf(p));
    if (bad.length) {
      console.log(`[FAIL] QA branch ${br} (${sha.slice(0, 7)}) touched disallowed files: ${bad.join(', ')}`);
      return 1;
    }
    const cp = runGit(['cherry-pick', '-X', 'theirs', sha]);
    if (cp.status !== 0) {
      runGit(['cherry-pick', '--abort']);
      console.log(`[FAIL] Cherry-pick failed for ${br} (${sha.slice(0, 7)}): ${(cp.stderr || '').trim()}`);
      return 1;
    }
    synced.push(`${br}(${sha.slice(0, 7)})`);
    const short = br.split('/').pop();
    queue = queue.filter((q) => !q.startsWith(short));
    if (branchWt[br]) runGit(['checkout', '--detach', 'HEAD'], branchWt[br]);
    runGit(['branch', '-D', br]);
  }
  writeListCap(path.join(cdir, 'wf_qa_queue'), queue, 20);
  if (!synced.length) {
    console.log('[PASS] No unmerged chore(qa): branches found.');
    return 0;
  }
  console.log(`[PASS] Synced QA branches: ${synced.join(', ')}`);
  if (fs.existsSync('docs/QA_REPORT.md')) {
    const line = fs.readFileSync('docs/QA_REPORT.md', 'utf8').split(/\r?\n/).find((l) => l.includes('综合结论'));
    if (line) console.log(line.trim());
  }
  return 0;
}

function parseArgs(argv) {
  const opts = {
    role: '', base: '', allowDirty: false, unattended: false, skipStamp: false,
    runTests: false, cmd: '', noGate: false, packQa: false, target: '', noWorktree: false, syncQa: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--role') opts.role = argv[++i] || '';
    else if (a === '--base') opts.base = argv[++i] || '';
    else if (a === '--allow-dirty') opts.allowDirty = true;
    else if (a === '--unattended') opts.unattended = true;
    else if (a === '--skip-stamp') opts.skipStamp = true;
    else if (a === '--run-tests') opts.runTests = true;
    else if (a === '--cmd') opts.cmd = argv[++i] || '';
    else if (a === '--no-gate') opts.noGate = true;
    else if (a === '--pack-qa') opts.packQa = true;
    else if (a === '--target') opts.target = argv[++i] || '';
    else if (a === '--no-worktree') opts.noWorktree = true;
    else if (a === '--sync-qa') opts.syncQa = true;
    else { console.error(`Unknown arg: ${a}`); process.exit(2); }
  }
  return opts;
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.runTests) {
    const rc = runTestsCmd(args.cmd);
    if (rc !== 0 || args.noGate) process.exit(rc);
    process.exit(runRoleGate(args.role || 'dev', args.base || null, args.allowDirty, args.unattended, args.skipStamp));
  }
  if (args.packQa) process.exit(packQa(args.target || null, args.noWorktree));
  if (args.syncQa) process.exit(syncQa());
  if (args.role !== 'dev' && args.role !== 'qa') {
    console.error('Usage: node scripts/wf_gate.mjs --role dev|qa | --run-tests | --pack-qa | --sync-qa');
    process.exit(2);
  }
  process.exit(runRoleGate(args.role, args.base || null, args.allowDirty, args.unattended, args.skipStamp));
}

main();
