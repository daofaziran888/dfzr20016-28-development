# 客服意图自动分拣台

客服人员将用户咨询文本输入分拣台，系统基于本地规则匹配和文本相似度计算自动预测意图分类，低置信度转人工复核，复核结果回流参与下一次匹配优化。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 咨询登记 | `inquiry` | 咨询记录 | 用户编号、咨询内容、咨询渠道 |
| 意图预测 | `intent_predict` | 预测结果 | 原始咨询、预测分类、置信度分数 |
| 人工复核 | `human_review` | 复核记录 | 原预测分类、人工判定、修正原因 |
| 意图分类 | `category` | 意图类别 | 类别名称、关键词集、优先级 |
| 关键词库 | `keyword_lib` | 关键词 | 关键词、所属类别、匹配权重 |
| 相似案例 | `similar_case` | 历史案例 | 参考咨询、参考分类、相似度分值 |
| 用户反馈 | `feedback` | 反馈记录 | 关联咨询、反馈类型、反馈日期 |
| 转接路由 | `routing` | 路由规则 | 意图类别、目标坐席、转接条件 |
| 模型统计 | `model_stats` | 统计指标 | 统计日期、总预测量、准确率 |
| 批量导入 | `batch_load` | 导入批次 | 数据来源、导入数量、导入日期 |
| 坐席管理 | `agent` | 坐席信息 | 坐席姓名、技能组、在线状态 |
| 升级报送 | `escalation` | 升级记录 | 咨询编号、升级原因、当前处理 |
| 应答模板 | `template_reply` | 话术模板 | 模板名称、适用类别、话术内容 |
| 响应时效 | `sla` | 时效记录 | 咨询编号、首次响应、解决时长 |
| 质检抽样 | `quality` | 质检记录 | 被检咨询、质检标准、抽检评分 |
| 知识条目 | `knowledge` | 知识库 | 条目标题、所属分类、内容摘要 |
| 标注工具 | `label_tool` | 标注数据 | 原始文本、标注类别、标注人员 |
| 阈值配置 | `threshold` | 配置参数 | 参数名称、当前阈值、生效时间 |

## 待转接办理单（可续办转接）

当客服选中的咨询主题**已经确认**、但当下没有同时符合「主题 + 技能」的可用坐席时，
可以先登记一张**待转接办理单**（模块 key：`pending_transfer`，服务：
`app/services/pending_transfer.py` 的 `PendingTransferService`）保留办理，
空态会写明原主题、所需技能、等候来历与同技能组坐席现状，而不是只显示“暂无数据”。

核心规则（由服务层强制，路由层不做业务判断）：

- **双匹配 + 组隔离**：只有档案已确认、在线，且 `技能组` 等于单上所需技能、
  并承接该主题（坐席主题字段或已确认路由指名；无显式绑定的主题按技能匹配）的坐席可接手；
  状态暂无时绝不占用其他技能组的名额。
- **一次受理、最多生效一个调度**：一张单同一时间只有一个生效中的确认请求；
  坐席离线→在线触发的「自动席位恢复」与主管「人工调度」、发送方重试都会收敛到
  同一次受理 / 同一个请求，不重复暂留同一席位容量。按 `受理编号`（如 `Q6`）、
  `咨询编号` 或 `id` 均可查单。
- **确认接手才占实额**：接单通知（确认请求）必须由被通知的接收坐席实际确认
  （其他坐席确认返回 `AGENT_MISMATCH`）；确认后办理单置「已接手」，并把来源咨询
  登记的 `负责人` 归属给该坐席。工作量仍只按咨询登记里**已归属且在办**
  （非已撤回）的记录结算。
- **暂留名额与容量**：`剩余名额 = 服务上限 - 已归属在办咨询数 - 未完成转接的暂留数`。
  待确认请求会暂留 1 个名额；请求超时（默认 300 秒，可用 `ttl_seconds` 调整，
  也可注入时钟 / 传 `now` 做时间可控验收）或被判定超时后释放，办理单回到「待转接」，
  可「过期后重新领取」并实际转接。容量视图同时返回上次确认请求的办理状态与
  实际已占用余量、暂留明细（含 Q6 这类咨询编号与请求 id）。
- **来历与改判留痕**：办理单快照不可变保存 `原主题` 与 `等候来历`；后续改判只向
  `改判记录` 追加（原主题变为 `当前主题`），历史确认请求 / 原份派单一律保留；
  「已转接记录」查询始终能返回原主题与等候来历。
- **故障可续查**：回包中断 / 接单失败只记录投递状态，服务端受理与暂留不丢；
  重试返回同一次受理，并可通过位置查询看到当前办理位置。

专用接口（前缀 `/api`，业务冲突统一 HTTP 200 + `{ ok:false, code, message }`）：

| 方法与路径 | 说明 |
| --- | --- |
| `POST /api/pending-transfers` | 登记待转接单（body 可用 `咨询编号/原主题/所需技能/创建人/等候来历`，支持 `idempotency_key`） |
| `GET /api/pending-transfers` | 列表（`status/topic/skill/ref/agent/keyword/page/size`） |
| `GET /api/pending-transfers/transferred` | 已转接记录（含原主题、等候来历、改判次数） |
| `GET /api/pending-transfers/{ref}` | 办理单详情（含全部确认请求、改判记录、事件轨迹） |
| `GET /api/pending-transfers/{ref}/location` | 实际办理位置 |
| `GET /api/pending-transfers/{ref}/capacity` | 重开单子时的上次请求状态 + 坐席容量 / 已占用余量 |
| `POST /api/pending-transfers/{ref}/dispatch` | 发出转接通知（可指定 `agent_ref`） |
| `POST /api/pending-transfers/{ref}/auto-dispatch` | 自动匹配符合主题+技能且有名额的在线坐席 |
| `POST /api/pending-transfers/{ref}/manual-dispatch` | 主管人工调度（已有生效请求时合并去重） |
| `POST /api/pending-transfers/{ref}/retry` | 重试，只返回同一次受理 |
| `POST /api/pending-transfers/{ref}/confirm` | 接收坐席实际确认接手（`agent_ref/confirm_by`） |
| `POST /api/pending-transfers/{ref}/reclaim` | 过期释放后重新领取并转接 |
| `POST /api/pending-transfers/{ref}/expire` | 超时扫描；body 带 `request_id` 时判定单条请求超时 |
| `POST /api/pending-transfers/{ref}/readjudicate` | 改判留痕（`new_topic/reviewer/reason`） |
| `POST /api/pending-transfers/{ref}/cancel` | 取消并释放暂留 |
| `POST /api/pending-transfers/{ref}/delivery-fault` | 记录回包中断 / 接单失败（验收辅助） |
| `GET /api/agent-capacity?skill=` | 坐席容量看板（在办、暂留、剩余与暂留明细） |
| `GET /api/agents/{agent_ref}/capacity` | 单个坐席容量 |
| `POST /api/agents/{agent_ref}/status` | 切换在线状态，变为在线时自动触发匹配通知 |
| `POST /api/agents/{agent_ref}/online` | 坐席离线→在线钩子，发出匹配单的接单通知 |

该模块同时注册在通用资源路由下：`/api/pending_transfer`（列表 / 登记 /
`/{id}/actions`，动作包括 `保留办理`、`发出接单通知`、`自动席位恢复`、
`主管人工调度`、`重试转接`、`确认接手`、`过期释放`、`重新领取`、`取消办理`）。
前端入口为左侧导航「待转接办理」（`/pending-transfer`，
`frontend/src/views/PendingTransferView.vue`）。Q6/Q7 全场景回归见
`backend/tests/test_pending_transfer.py`（13 个用例，含 TestClient 端到端流程）。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 工作台使用

分类器在本机用带标签的反馈样本构建 TF-IDF 向量，按余弦相似度寻找邻近样本。样本不足或类别分数接近时转人工复核，复核记录会进入后续预测。无需模型密钥。
