---
name: luoqi-workflow
description: 双 Session 防膨胀 AI-Native 研发与异步独立 QA 工作流（v3），采用单包交接（One-Pack Handoff）+ 双工作树异步流水线 + L1/L2/L3 分级 QA。触发词：luoqi-workflow、初始化项目、初始化开发框架、改造项目、迁移开发框架、进入 DEV 角色、进入 QA 角色、独立验收、并行验收、断点续开发。
---

# luoqi-workflow · 单包交接 + 双工作树异步研发工作流（v3）

## 1. 核心理念与机械门禁边界

1. **4 工作流文件 + 1 门禁脚本**：项目内工作流管控文件固定为 4 个（`AGENTS.md`、`docs/SPEC.md`、`docs/STATE.md`、`docs/QA_REPORT.md`）+ 1 个零依赖门禁脚本（`scripts/wf_gate.py` 或纯 Node `scripts/wf_gate.mjs`）。允许在 `AGENTS.md` 白名单挂载静态专项规范（如 `README.md`、`DESIGN.md`、部署手册），严禁新增白名单外的过程文档。
2. **Single-Writer 正交写权限隔离（消灭冲突 + 机械检验）**：
   - **DEV 独占写**：业务源码、常规测试、`docs/SPEC.md`、`docs/STATE.md`。严禁改动 `tests/qa_regression/`、`docs/QA_REPORT.md`、`scripts/wf_gate.*`；改动测试基建触发黄灯预警；`--unattended` 自动返工严禁改 `SPEC.md`/`AGENTS.md`/测试基建。
   - **QA 独占写**：`tests/qa_regression/`、`docs/QA_REPORT.md`。**严禁修改业务源码、`docs/SPEC.md`、`docs/STATE.md`、`scripts/wf_gate.*`**；QA 运行门禁优先直接执行全局技能目录下的只读原版 `wf_gate`。
3. **软上限哲学（保精确、防压缩失真）**：4 个文件行数均为**软上限**（超限仅黄灯预警，不阻断流转）。严禁为了压行数删减精确阈值、分母口径、枚举映射或已否决陷阱。
4. **单包交接 + 双工作树异步流水线（Fire-and-Forget）**：
   - DEV 提交快照 `S_N` 并将交接信息封存进 `docs/STATE.md` 后，执行 `wf_gate --run-tests` 静默跑全量底盘并向 `.git/wf_test_stamps` 盖 `HEAD^{tree}` 印章、入队 `wf_qa_queue`。
   - QA 一律在独立 `../<repo>-qa` 工作树（`qa/<short_sha>` 分支）运行 `wf_gate --pack-qa` 验收历史快照 `S_N`；DEV 主目录 **0 秒等待**，立刻覆写 `STATE.md` 开启下一轮或归还对话控制权。
5. **预授权沙盒 + 越界 4 要素申请**：命中 `AGENTS.md`「QA 预授权沙盒清单」可直接开跑；仅触及生产环境、真实付费 API、用户日常浏览器或脱敏样本时，按 [chaos-cards.md](references/chaos-cards.md) 发 4 要素申请。

---

## 2. 模式路由表（日常流零冗余读取）

| 模式 | 触发词示例 | 必读参考文件 |
| :--- | :--- | :--- |
| **`init`** | `初始化项目`、`初始化开发框架` | [templates.md](references/templates.md)、[wf_gate.py](scripts/wf_gate.py) / [wf_gate.mjs](scripts/wf_gate.mjs) |
| **`migrate`** | `改造项目`、`迁移开发框架` | [templates.md](references/templates.md)、门禁脚本、[few-shots.md](references/few-shots.md)（Few-Shot 5） |
| **`dev`** | `进入 DEV 角色`、`断点续开发`、或由 `AGENTS.md` 首行触发 | 已有 `docs/STATE.md` 时**免读** `templates.md` 与 `few-shots.md`（仅首次建单按需参考） |
| **`qa`** | `进入 QA 角色`、`独立验收`、`并行验收` | **L1/L2 日常验收免读全部参考文档与完整 `SPEC.md`**（仅跑 `--pack-qa`）；仅 **L3 阶段终审**读取 [chaos-cards.md](references/chaos-cards.md) |

---

## 3. 4 文档（软上限）+ 1 门禁契约

| 文件 | 软上限 | 写权限 | 核心职责 |
| :--- | :---: | :--- | :--- |
| `AGENTS.md` | ~60 行 | DEV（经确认） | 前 5 行强绑 `luoqi-workflow`；定位/形态、部署契约、测试/快测/门禁命令、DEV/QA 沙盒、预授权清单、外部钩子、红线 |
| `docs/SPEC.md` | ~300 行 | DEV（拍板后） | ①《核心不变量》②《已否决陷阱》③《模块现行规则与耦合索引》④ 部署/输出硬约束 ⑤《已知延后边界》 |
| `docs/STATE.md` | **~60 行** | **仅 DEV** | 上半区：状态头（`round_base_sha`）、最近 2 轮摘要、本轮契约；下半区：8 行《交测运行包》（改动文件、秒级靶向命令、Oracle 对账焦点、沙盒入口、`TEST_DISPUTE`） |
| `docs/QA_REPORT.md` | **~65 行** | **仅 QA** | 顶部含 `target_sha` + 红绿灯 + 环境真实度 + 门禁体检 → 置顶 `D-xx`（含用户已批示栏）→ `B-xx` 表 → `TEST_DISPUTE` 裁定 → 覆盖矩阵（≤5 行）→ 残余盲区 → ≤3 条体感抽查（无问题单行写“无”） |
| `scripts/wf_gate.*` | 零依赖 | 固定只读 | `--role dev/qa`（Single-Writer + 业务代码树印章）、`--run-tests`（静默全量 + 印章池 + 入队）、`--pack-qa`（建 worktree + 自动判定 `QA_TIER=T0/T1/T2` 与 `SUGGESTED_MODEL`）、`--sync-qa`（零冲突异步合入 `qa/*`）、`--pre-deploy`（净仓/清队列/代码树印章/绿灯报告四重发布前硬门禁） |

---

## 4. 异步流水线状态机与回流规则

```text
[DEV 主目录]                                          [QA 独立工作树 ../<repo>-qa]
DISCUSSING（扫 SPEC 不变量/陷阱 + 拍板）
  │ 记录 round_base_sha + 冻结 STATE.md 上半区
  ▼
BUILDING（编码期仅跑秒级单测；写完填交测运行包并 commit S_N）
  │ 跑 1 次 wf_gate --run-tests（静默全量 + 盖 tree 印章 + 入队）
  ├── 0 秒等待，立刻覆写 STATE.md 开干下一轮 / 归还对话 ────(后台异步投递 S_N)──▶ --pack-qa 检出 S_N（qa/<sha>）
  │                                                                                │ L1/L2/L3 验收 + chore(qa)
  ◀── 空闲或下次提交前跑 wf_gate --sync-qa 异步回收 ◀──────────────────────────────┘
       ├── 🟢 可发布：直接合入回归测试，继续主线
       ├── 🟡 B-xx ：不回退当前工作，顺手合入当前轮次一并修完送检
       └── 🔴 P0 / D-xx：在当前干净节点暂停，呈报用户拍板
```

- **分级路由（`QA_TIER`）与 Fast-Track**：`--pack-qa` 按 diff 自动判定三档并输出 `QA_TIER` + `SUGGESTED_MODEL`：
  - **T0（免 QA）**：仅 `.md` / `.txt` / `.css` / 纯测试改动（零业务代码 `.py/.js/.ts...` 变更），DEV 过秒级检查 + `--role dev --skip-stamp` 后即可置 `DONE`；**绝不按行数豁免业务代码**。
  - **T1（轻量异步｜`flash` / L1 `flash_lite`）**：常规业务小改（≤4 业务文件、≤300 业务行，且未命中 `AGENTS.md` `critical_paths` 或内置高危词典）。DEV 可仅跑秒级靶向单测并 `--role dev --skip-stamp` 后立即重启本地服务交用户（0 秒等 QA），后台派 `flash` 按「1+1+1」契约（主流程真值 + 边界脏数据 + 负向错误，禁 mock 核心被测函数，回归 ≤150 行、报告 ≤40 行）异步验收。
  - **T2（深度异步｜`inherit` / L1 `flash`）**：命中 `critical_paths` / 路径或 Diff 高危词典 / `>4` 业务文件 / `>300` 业务行。DEV 跑 1 次 `--run-tests` 盖业务代码树印章后，**同样先重启本地服务交用户或切下一轮，后台异步跑 QA**。
  - **发布收口（`--pre-deploy`）**：无论中间走了几轮 T0/T1，发布线上前必须通过 `wf_gate --pre-deploy`（净仓 + `wf_qa_queue` 与未合入 `qa/*` 清零 + 当前业务代码树持有效全量印章 + `QA_REPORT` 无 `🔴/🟡`/`B-xx`/`<待批示>`，非阻塞低优 `D-xx` 放行）。
- **紧急插单（Hotfix）**：若 `STATE.md` 未 `DONE` 插入无关紧急修复，用 `git worktree` 或 `git stash push -u -m "wip-round"` 隔离处理。
- **任意窗口拍板**：在 QA 窗口批示 `D-01 A` 时，QA 写入 `docs/QA_REPORT.md`「用户已批示」栏并更新 `chore(qa)` commit，DEV 经 `--sync-qa` 读取同步 `SPEC.md`。

---

## 5. 四大模式执行 SOP

### Mode 1：`init`（空项目初始化）
1. 静默嗅探目录自动预填 80%，仅对缺失项发 1 次极简确认。
2. 按 [templates.md](references/templates.md) 创建 4 文档，复制 [wf_gate.py](scripts/wf_gate.py) 或 [wf_gate.mjs](scripts/wf_gate.mjs) 至 `scripts/`，建 `tests/qa_regression/`；若无 `.git` 先 `git init` 并提交 `chore(init): luoqi-workflow scaffold`，跑通 `--role dev` 后转 `dev`。

### Mode 2：`migrate`（已有项目改造）
1. 先跑 `git status -sb`（有未提交业务脏改动先让用户 commit/stash）；只读盘点现有 `.md`、测试入口与部署配置。
2. 输出《迁移映射表》等用户确认：保留原全量测试入口并挂接 `tests/qa_regression/`（禁建空 `tests/unit/` 架空旧测试）；白名单原位保留成熟规范；旧文档移入 `docs/archive/`。
3. 无损生成 4 文档 + `scripts/wf_gate.*`（不变量标注 `[源自旧文档]` / `[仅从代码反推-待确认]`）。
4. 先提交 `chore(migrate): adopt luoqi-workflow`，再跑通原有全量测试与 `--role dev` 自检。

### Mode 3：`dev`（DEV Session 工作流）
1. **冷启动探针（≤5 行）**：跑 `git status -sb` + `git log -n 3 --oneline`（若存在中断脏改动先跑测试诊断，禁盲写）；先跑 `wf_gate --sync-qa` 回收已完结异步 QA 分支，再读 `AGENTS.md`、`docs/STATE.md`、`docs/SPEC.md`（及命中耦合子模块）、`docs/QA_REPORT.md`。
2. **需求冲突扫描**：对照《核心不变量》《已否决陷阱》及耦合子模块找冲突与盲区，用 A/B 选择题让用户拍板。
3. **冻结与极速编码**：记录 `round_base_sha` 并填写 `docs/STATE.md` 上半区（按需打 `chore(plan): freeze`）→ 切 `BUILDING`；**编码中途只跑秒级单文件快测**（不在每个小里程碑重复跑慢全量）。
4. **按档交测与真异步投递**：写完代码、填好 `STATE.md` 下半区《交测运行包》并 commit 后——T2 跑 1 次 `wf_gate --run-tests`；T0/T1 可仅跑秒级单测后过 `wf_gate --role dev --skip-stamp`（发版前由 `--pre-deploy` 补齐全量印章）。随后按 `--pack-qa` 给出的 `QA_TIER` 与 `SUGGESTED_MODEL` 路由：
   - **通道 A（后台异步 QA Subagent｜Fire-and-Forget）**：仅当宿主具备独立上下文 Subagent 时使用，**严禁传入 DEV 历史**；按 `SUGGESTED_MODEL` 传 `Model`（`T1 -> flash`，`T1 L1 -> flash_lite`，`T2 -> inherit`，`T2 L1 -> flash`；`T0` 免派）。下发以下 **自包含 Prompt** 后**立即重启本地服务交用户验收或切入下一轮，绝不阻塞等待**：
     ```text
     你是独立 QA（无需读取 SKILL.md、templates/few-shots/chaos-cards 或完整 SPEC.md）。
     1. 回合1：运行全局只读脚本 `python "<SKILL_DIR>/scripts/wf_gate.py" --pack-qa`（纯 Node 用 `wf_gate.mjs`），在输出的 `QA_WORKTREE` 目录内开展验收；若 `MODE=L1_DELTA` 仅审增量 diff 与重跑红灯用例（≤3回合）。
     2. 回合2：`git diff -U5 <BASE>..<TARGET>` 只看变更 hunk（严禁整篇 read_file 未改老文件）；若交接包附带 `L2 UE ANXIETY PROBE`，同回合顺手按4条探针排查用户焦虑：仅4类硬伤（卡死无出口/静默失败/误删无确认/底层码裸露）入 `B-xx [UE]`，主观偏好进 `D-xx`（若 STATE 已声明全局拦截器接管则免重复报错）。
     3. 回合3：直接编写 `tests/qa_regression/test_<round>.py`（`QA_TIER=T1` 严格按交接包「1+1+1」最小契约限 ≤150 行、禁 mock 核心算子；`T2` 含完整 Oracle 真值对账 + 边界混沌测试；严禁在终端手搓 python -c 试错）。
     4. 回合4：只跑交接包里的「秒级靶向测试命令」+ 你刚写的 qa_regression（若 `STAMP=VALID` 或 `QA_TIER=T1` 免重跑慢全量；若发现非纯视觉 Bug 须先实跑确认 FAIL）。
     5. 回合5：在 QA_WORKTREE 覆写 `docs/QA_REPORT.md`（T1 ≤40 行 / T2 ≤65 行，置顶 target_sha/D-xx/B-xx，无问题单行写“无”，禁写 STATE.md；L2 矩阵 UE 行标「🔍 静态过审（待 L3 实机）」，禁虚标 ✅），提交 `chore(qa): <round>` 并跑全局只读 `wf_gate --role qa`。
     返回：`QA_BRANCH`、`QA_TIER`、`综合结论`、`D-xx`/`B-xx` 摘要，提示 DEV 运行 `wf_gate --sync-qa` 回收。
     ```
   - **通道 B（手动并行 / L3 阶段终审）**：给出 `target_sha`，由独立 QA Session 在 `../<repo>-qa` 验收。

### Mode 4：`qa`（独立 QA Session｜L1 / L2 / L3 三级档位）
1. **L1 · 差量复验（返工专用｜≤ 3 回合）**：跑全局只读 `wf_gate --pack-qa` 拿到 `MODE=L1_DELTA`（上轮 `B-xx` + 增量 diff + 红灯测试名）→ 只跑红灯回归用例 + 靶向单测确认转绿 → 更新 `QA_REPORT.md` 提交 `chore(qa)` 并跑 `wf_gate --role qa`。
2. **L2 · 标准靶向验收（日常默认｜≤ 5–6 回合）**：严格按上述 5 回合执行——`--pack-qa` 自动切片包（含按需注入的 4 条 UE 焦虑探针）→ `git diff -U5` Hunk 审计 → 一步写 `tests/qa_regression/test_<round>.py`（覆盖内置 4 条稳定性铁律与 Oracle 对账）→ 秒级靶向测试（凭 `STAMP=VALID` 免跑慢全量）→ 写 ≤65 行报告（UE 行标 `🔍 静态过审（待 L3 实机）`）+ 提交 `chore(qa)` + 全局只读 `wf_gate --role qa`。
3. **L3 · 重型全混沌终审（仅阶段收官 / 上平台发布前）**：在 `../<repo>-qa` 加载 [chaos-cards.md](references/chaos-cards.md) 全套卡片（Card A–E），在 `AGENTS.md` 预授权沙盒端口/库上运行无头浏览器（实测 DOM/z-index/滚动/Console 与真实 UE）、双用户并发串台、容器/网关与慢速大样本压测，并复核全量底盘。
