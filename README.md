# geowiki

一款专注地质领域的百科全搜。

## 当前阶段

当前应用版本为 **v3.2.0**。已部署的私有/云端生产知识与检索运行时仍为 **`v4-hybrid-fixed20-p1fix-t094-v1`**。本地复测修复候选 **`v4-hybrid-fixed20-structure-t096-v1`** 已通过独立本地验收，最终Manifest SHA-256为 **`60086652d36e8f6ca6658c8f6305d2abefdd534fec9182d5516733bd3c015236`**；这不表示已部署、已重启线上服务或已替换T094。当前T096工作树已经修改T094固定导入闭包内的源码，因此不能从本工作树直接重部署T094；回滚必须使用T096部署前创建的完整`BACKUP_ID`，或独立冻结并通过哈希验证的T094发布包。系统已具备私有知识库问答、受控 Agentic RAG、统一问答入口、自动检索深度选择、面向下游 Agent 的结构化证据接口、持久化跨文档研究任务、统一问题分类与多级业务确认、大模型第一语义阶段、按证据目标拆解的复合关系检索、矿业权办事流程关系检索、邀请码与邮箱验证注册、登录会话、用户 API Key、每日次数配额、会话历史、标准目录、开发者控制台，以及由管理员审核发布的领域词典治理入口。

网页只提供一个问答入口。后端根据问题的明确程度、证据槽位和任务复杂度自动选择直接查证或异步综合研究。直接查证链路为：认证/限流 -> 低成本领域门控 -> 当前问题与最近用户问题 -> DeepSeek 错别字校准、意图理解、歧义判断与受保护规划 -> 业务 Schema 校验 -> FTS5 关键词与 Qwen 向量并行召回 -> RRF、头部保护与结构保留 -> 条款级证据审查 -> 最多一次补充检索 -> 受证据约束的回答。T094 将 fixed-20 生产实现抽取到不依赖历史 A/B 或 Gold 文件的包内模块，并继续让 Final 证据保留、证据充分性判断和答案生成共享 T092 的哈希绑定 `TechnicalSufficiencyDecision`；缺失、篡改或版本不一致时会安全拒绝。综合研究复用同一问题分类，再进入候选目录枚举、逐文件限定检索、AND 证据组校验、结构化事实抽取、对比矩阵和覆盖说明。

已部署的T094私有语料包含156份文档、20,670个内容单元和23,250个检索叶节点。本地T096候选复用T095已经验收的结构知识资产，包含156份文档、3,645页、20,676个内容单元、24,174个检索行，其中23,256个可检索并具有持久化的`qwen3.7-text-embedding` 1024维向量；本轮改变的是Evidence边界和完整Python导入闭包，不重建这些知识资产。两套运行时都使用独立FTS5和精确余弦扫描，不使用ANN或知识图谱。私有`/knowledge/*`仅供后端调用，公网不得访问。

T096的不可变本地验收身份以Git忽略的`data/knowledge_base_v4/runtime_private/hybrid_fixed20_t096_v1/runtime_manifest.json`及`data/knowledge_base_v4/reports/t096_retest_remediation_acceptance.md`为准，当前Manifest SHA-256为`60086652d36e8f6ca6658c8f6305d2abefdd534fec9182d5516733bd3c015236`。它绑定63个Python导入闭包文件、语料`d9ea12d5...a3b0`和私有注册表`f00f17ee...9c301`；连续两次重放保持字节一致。进入导入闭包的任一Python文件变化都会使本验收身份失效并要求重新构建和回归。

本轮发布门禁加固开始前，任务书绑定的`8ef6afab389c7b4c70943532bfc5fed2cb71e4e1`基线曾记录420/420扩展测试、401/401生产基线核心测试及四个私有受理审查用例各10次的量化回归：40/40合同通过，70/70必需证据目标覆盖，受控精确条款定位10/10，受控单文档结构完整、唯一、有序各10/10，错误标准替代0%，配额40/40；本地禁联网回归的P95墙钟为175.349 ms、`knowledge_ms`为155.858 ms。这些是发布加固前的候选基线，不是当前未提交工作树或下一发布提交的最终回归结论；必须在形成新的本地发布提交后，重跑T096正式集合、`origin/main`基线集合、发布门禁专项和40次量化回归，再刷新最终数字。真实问题、标准映射和期望证据只保存在Git之外的私有验收套件中，公开仓库仅记录套件摘要和聚合指标。上述数字也不代表云端状态或包含真实模型、查询Embedding调用的线上时延。私有`.env`、云端和GitHub仍选择T094，发布、推送和部署仍须分别获得授权。

T096上线门禁使用外部审批Schema v2：审批必须同时绑定完整Git commit、Git跟踪生产范围的规范化`path + git_mode + byte SHA-256` bundle、Runtime Manifest、63文件import closure、corpus、既有云端虚拟环境的只读依赖指纹和私有线上验收套件摘要，且明确授权部署、激活和服务重启。切换期不联网安装依赖；远端根权限互斥锁和一次性审批标记阻止并发或重复切换。切换前必须在服务仍运行时证明线上旧Runtime身份并生成经tar、逐文件哈希和SQLite完整性验证的自包含`BACKUP_ID`，其中包括旧Runtime全部资产和虚拟环境；停服后到公网API启动前，应用库与候选库的逐表逻辑身份必须保持完全一致。任一项失败均不允许继续。部署脚本完成健康与Evidence 1.1 OpenAPI检查后只报告`cutover_complete_pending_online_acceptance`，真实问题、配额及request/trace线上验收仍需使用Git之外的受控fixture另行执行。详细操作见`deploy/README.md`。

发布后验收固定为六阶段：“无网络预检 → 生产审计窗口`begin` → 唯一一次线上执行 → 生产审计`finish` → 离线finalize → 离线promote”。Trace Audit v2同时绑定部署记录、生产bundle、实际导出器、窗口、三份导出和全部Manifest正式资产聚合身份；缺少任一权威只读导出时必须停止，不能从客户端回答反推审计值。

`POST /api/ask` 与 `POST /api/evidence` 共用同一套问题理解、混合召回、证据重排、权威锚点和充分性判断。前者继续生成面向用户的答案；后者在答案合成前停止，只向经认证和配额控制的下游 Agent 返回限长、可追溯的结构化证据，不开放私有 `/knowledge/*` 或全量正文。

当前结构化证据合同为 **Evidence Schema 1.1**。下游自动组织结论至少要求`status=ready && answerable=true && manual_review_required=false`，并只能使用返回的`sources`；`has_clause_level_evidence=true`只说明至少存在一条可审计的条款级直接证据，不代表全部必需目标均已覆盖。`ready`响应中的每个`Source`都必须满足直接证据审计不变量，未治理的背景候选只能留在内部诊断中，不得混入公开`sources`。响应通过`target_coverage`、`evidence_relations`、`reason_codes`、扩展`knowledge_snapshot`、`applied_filters`、`recommended_action`、`request_id/trace_id`和规范比较人工复核信号提供机器可读审计信息。`unit_id`保留旧版检索叶语义，新接入应同时保存`retrieval_unit_id`和`content_unit_ids`，不能假定二者相同。

`conflicts`关系不能由原始`governed=true`、关键词接近或模型推断产生。它必须来自绑定当前快照的完整审批证明，每侧引用都经规范位置＋不可变资产双定位及引文哈希校验；一旦返回已证明冲突或无法证明等价，下游必须转人工复核。

Evidence引用不假定所有官方材料都有标准号。有编号的标准或文件使用`standard_no + clause_no/section_path`定位；没有编号的官方办事指南等材料允许`standard_no=null`，但必须使用稳定`document_id + clause_no/section_path`定位。两类来源都必须同时满足文档定位和文档内部位置定位，不能仅凭标题或引文成为可自动采用的直接证据。

无编号材料的真实文档定位不写入公开代码，而由Git忽略的私有reference registry把语义别名映射到当前快照内的稳定定位。T096候选继续治理2个别名、4个引用，并将当前私有注册表、Manifest、corpus和retrieval快照共同绑定；文件缺失、哈希漂移、快照不匹配或别名数量异常时，系统在检索前失败关闭。

同一Evidence端点还支持受治理的单文档结构枚举：明确给出标准号和附录/章节后，系统按Manifest声明的父子范围返回`document_structure`，不经过普通Top-K截断；只有`complete=true`、结构异常为空且全部Evidence门槛通过时，调用方才能把目录视为完整。

`/api/evidence`公开支持`question`、关联用`session_id`，以及`filters.domain`、`document_types`、`standard_numbers`、成对`authority_refs`和同一直接父节点内的`clause_ranges`。未知字段返回HTTP 422；公开过滤与问题中明确写出的标准/条款冲突时返回HTTP 409，不能静默覆盖。`applied_filters`回显规范化后的实际范围。该接口的`session_id`不读取历史；`ready`及域内证据不足各消费1个配额单位，澄清和领域外消费0。

`POST /api/evidence`和`POST /api/research/tasks`支持可选`Idempotency-Key`。同一认证身份、同端点和同请求体在24小时内重试时重放原HTTP状态与原JSON，不重复调用模型、扣减/预留配额、创建或调度任务；不同请求体复用同一键或首请求仍在执行时返回HTTP 409。完整字段、上限、重放Header和兼容说明见`docs/API_SPEC.md`及`docs/OPENAPI_QUICKSTART.md`。

## 文档

- `docs/PRD.md` - 产品需求文档
- `docs/ARCHITECTURE.md` - 当前生产与本地代码架构
- `docs/API_SPEC.md` - 前后端与知识库接口约定
- `docs/OPENAPI_QUICKSTART.md` - 公开 QA API 调用说明和示例
- `docs/WIREFRAMES.md` - 页面原型说明
- `docs/KNOWLEDGE_BASE_REQUIREMENTS.md` - 知识库构建要求
- `docs/LICENSING_AND_REPOSITORIES.md` - 双许可证与仓库策略
- `docs/V1_RELEASE.md` - v1.0 架构、验收结果与私有数据边界
- `docs/V2_RELEASE.md` - v2.0.x 双模式、定义问答、深度研究及补丁说明
- `docs/V3.0.2_RELEASE.md` - v3.0.2 技术试验等级关系修复说明
- `docs/V3.0.3_RELEASE.md` - v3.0.3 阶段性技术要求与深度研究修复说明
- `docs/V3.1.0_RELEASE.md` - v3.1.0 模型优先语义理解与证据目标检索说明
- `docs/V3.1.1_RELEASE.md` - v3.1.1 未验证文件引用拦截说明
- `docs/V3.1.2_RELEASE.md` - v3.1.2 外推对比深度研究修复说明
- `docs/V3.1.3_RELEASE.md` - v3.1.3 外推事实规范化说明
- `docs/V3.2.0_RELEASE.md` - v3.2.0 证据治理与事实校验说明
- `docs/V3.1.4_RELEASE.md` - v3.1.4 采矿权申请材料修复说明
- `docs/M10_RETRIEVAL_EVALUATION.md` - v1.0.6 查询改写、Multi-Query、MMR 与 ANN 评估结果

## 本地配置

`.env` 仅用于本地模型/API 配置，不提交到 Git。完整、与当前代码同步的模板是 `.env.example`；下面只列最关键的调用与规划项，避免复制两套配置后发生漂移。

示例：

```text
OPENAI_API_KEY=<your-model-api-key>
OPENAI_BASE_URL=https://api.deepseek.com
OPENAI_MODEL=deepseek-v4-flash
QUESTION_RESOLUTION_ENABLED=true
QUESTION_RESOLUTION_MAX_TOKENS=900
QUESTION_RESOLUTION_MIN_CONFIDENCE=0.55
UNIFIED_QUERY_PLANNING_ENABLED=true
PROMPT_LAYOUT_VARIANT=schema_prefix
DEFINITION_ANSWER_MAX_TOKENS=1600
RESEARCH_PLANNER_MAX_TOKENS=1000
RESEARCH_ANALYSIS_MAX_TOKENS=1800
RESEARCH_ANALYSIS_BATCH_SIZE=4
RESEARCH_ANSWER_MAX_TOKENS=2200
RESEARCH_MAX_DOCUMENTS=60
RESEARCH_DOCUMENT_CONCURRENCY=4
RESEARCH_GLOBAL_CONCURRENCY=1
KNOWLEDGE_BASE_URL=
ENABLE_SYNC_WEB_SUPPLEMENT=false
API_KEYS=
API_KEY_REGISTRY_PATH=
REDIS_URL=redis://127.0.0.1:6379/0
RATE_LIMIT_ENABLED=true
RATE_LIMIT_PER_MINUTE=30
APP_DB_PATH=data/app/application.sqlite
DOMAIN_LEXICON_RUNTIME_PATH=data/app/domain_lexicon_runtime.json
AUTH_REQUIRED=true
REGISTRATION_ENABLED=true
SESSION_COOKIE_NAME=kb_session
SESSION_COOKIE_SECURE=false
SESSION_TTL_HOURS=168
DAILY_QUOTA_DEFAULT=10
QUOTA_TIMEZONE=Asia/Shanghai
EMAIL_VERIFICATION_ENABLED=true
EMAIL_VERIFICATION_SECRET=<long-random-secret>
EMAIL_CODE_TTL_MINUTES=10
EMAIL_CODE_COOLDOWN_SECONDS=60
EMAIL_CODE_DAILY_LIMIT=5
EMAIL_DEBUG=false
EMAIL_PROVIDER=agentmail
AGENTMAIL_API_KEY=<your-agentmail-token>
AGENTMAIL_INBOX_ID=geowiki@agentmail.to
AGENTMAIL_BASE_URL=https://api.agentmail.to/v0
```

`KNOWLEDGE_BASE_URL` 为空时，系统不会编造答案，会返回证据不足提示。知识库服务完成后，填入知识库后端地址即可接入 `/knowledge/search` 和 `/knowledge/standards`。

`QUESTION_RESOLUTION_ENABLED=true` 会在配额预留和知识库检索前，对可能改变目标标准、业务事项或结论的歧义进行结构化确认。确认状态会保存在应用数据库中；API 客户端优先提交 `clarification_id` 与 `option_id`，服务端会保留原问题、已确认槽位和会话上下文。明确问题继续走快速路径，确认响应不扣次数。

`PROMPT_REGISTRY_ENABLED=true` 启用版本化提示词注册表。默认只加载基线提示词；`PROMPT_CALIBRATION_ENABLED=false` 时不会启用校准变体。可用 `PYTHONPATH=src .venv/bin/python scripts/evaluate_prompt_registry.py` 校验 30 条离线校准样本覆盖，再按意图小范围开启灰度。

当前 v4 稠密路线使用阿里云百炼 `qwen3.7-text-embedding`，文档向量是与语料哈希绑定的 1024 维持久化矩阵，查询时执行精确余弦 Top-60，并与关键词路线并行融合。查询 Embedding 有独立短超时、重试、内存缓存和相同并发请求合并；失败时安全退回关键词路线。当前运行时不创建或读取 ANN/KG。历史 v3 的 `text-embedding-v4`、SQLite 向量表和 USEARCH 工具仅用于回滚或历史复现实验，不是现行生产链路。

v4 语料、检索叶、FTS 和向量矩阵均属于私有运行资产，不提交 Git。其本地启动和哈希校验方法见 `docs/KNOWLEDGE_BASE_MVP_RUNBOOK.md`。

本地知识库证据不足时，公共`/api/ask`与`/api/evidence`只返回事实化`reason_codes`和确定性的`recommended_action`，不隐式联网、不写候选区，也不创建持久化知识缺口任务；重复请求因此不会产生重复治理记录。即使历史配置保留`ENABLE_SYNC_WEB_SUPPLEMENT=true`，Evidence 1.1公共读主链也不会据此执行同步补库。官方来源补充、OCR和候选入库必须由独立、显式授权的知识治理流程完成。

联网或 OCR 新获得的数据应先进入候选暂存区，管理员确认后才进入正式知识库和索引。

## 本地运行

安装依赖：

```bash
source .venv/bin/activate
pip install -r requirements.txt
```

将 AgentMail token 写入 `.env` 后，创建或复用 `geowiki` 发件箱并生成验证码签名密钥：

```bash
PYTHONPATH=src .venv/bin/python scripts/setup_agentmail.py
```

token、验证码签名密钥和 `.env` 都不得提交到 Git。

启动 API：

```bash
PYTHONPATH=src uvicorn mining_qa.api:app --host 127.0.0.1 --port 8000
```

打开页面：

```text
http://127.0.0.1:8000
```

首次使用先创建管理员账号和邀请码：

```bash
PYTHONPATH=src .venv/bin/python scripts/manage_accounts.py create-admin --account admin --display-name 管理员
PYTHONPATH=src .venv/bin/python scripts/manage_accounts.py create-invite --label "第一轮内测" --admin-account admin
```

管理员创建时会安全提示输入密码；邀请码明文只显示一次。注册用户默认每天拥有 10 个配额单位，网页问答和用户 API Key 共用。系统自动选择的直接查证消费 1 个单位，综合研究消费 3 个单位；兼容 API 从同一直接答案升级综合研究时只追加 2 个单位。领域外拒答不消费，系统异常和排队阶段取消的研究任务退回预留单位。

管理员可以修改长期日上限，或给指定用户增加当天次数：

```bash
PYTHONPATH=src .venv/bin/python scripts/manage_accounts.py set-daily-limit --account user@example.com --limit 20 --reason "扩大测试范围" --admin-account admin
PYTHONPATH=src .venv/bin/python scripts/manage_accounts.py add-quota --account user@example.com --count 5 --reason "专项测试" --admin-account admin
```

管理员侧栏中的“领域词典”用于治理用户口语表达、规范术语、意图触发、检索扩展和证据约束。新表达只能先保存为候选；候选必须处于待审核状态，包含正向示例、容易误判的反例和审核记录，并通过最新规则的上线前预览后才能批准。批准、驳回、停用和恢复均写入审计记录；正式词条的修改会生成新候选，不直接覆盖运行规则。

批准或停用后，系统原子更新 `DOMAIN_LEXICON_RUNTIME_PATH`，API 与私有知识库按文件修改时间自动重载，无需重启。该运行时文件、应用数据库和审核数据位于 `data/`，不得提交 Git。

健康检查：

```bash
curl http://127.0.0.1:8000/health
```

命令行提问。以下`SYN/T`编号、文件和问题均为公开接口的合成占位示例，不代表知识库实际收录，也不是私有验收用例：

```bash
PYTHONPATH=src python -m mining_qa "请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。"
```

API 调用示例：

```bash
curl -X POST http://127.0.0.1:8000/api/ask \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -d '{"question":"请依据SYN/T 9001-2099第1.2.3条核验合成审查要求。"}'
```

兼容 API：显式创建综合研究任务：

```bash
curl -X POST http://127.0.0.1:8000/api/research/tasks \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: kb_live_xxx' \
  -d '{"question":"请比较SYN/T 9001-2099与SYN/T 9002-2099对合成审查步骤的示例差异。"}'
```

使用返回的 `task_id` 查询 `/api/research/tasks/{task_id}`；任务完成后读取 `/api/research/tasks/{task_id}/result`。

默认要求登录或用户 API Key。用户登录网页后在“开发者”页面创建密钥，网页问答和该账号的全部 API Key 共用每日次数。调用日志写入本地 `data/api_calls.jsonl`，不会提交到 Git。

旧 API Key registry 仅用于内部回归和兼容，默认写入 `data/api_keys.json`，只保存 key hash 和元数据：

```bash
PYTHONPATH=src .venv/bin/python scripts/manage_api_keys.py create --name test-client --purpose "local testing"
PYTHONPATH=src .venv/bin/python scripts/manage_api_keys.py list
PYTHONPATH=src .venv/bin/python scripts/manage_api_keys.py disable key_xxxxxx
PYTHONPATH=src .venv/bin/python scripts/manage_api_keys.py enable key_xxxxxx
```

创建命令输出的 `api_key` 只显示一次，需要当场保存。`.env` 中的 `API_KEYS` 仍作为 legacy key 兼容。

交互式 OpenAPI 文档：

```text
http://127.0.0.1:8000/docs
http://127.0.0.1:8000/redoc
http://127.0.0.1:8000/openapi.json
```

更多调用示例见 `docs/OPENAPI_QUICKSTART.md` 和 `examples/api_client.py`。

限流默认启用，优先使用 Redis；Redis 不可用时自动降级到本地内存限流。本地安装 Redis：

```bash
sudo apt-get update
sudo apt-get install -y redis-server
sudo systemctl enable --now redis-server
redis-cli ping
```

用量统计：

```bash
curl http://127.0.0.1:8000/api/usage -H 'X-API-Key: kb_live_xxx'
```

## 知识库 Mock 与回归测试

不加载私有 v4 运行资产时，可以用内置 mock 服务验证公共/私有 API 合同：

```bash
PYTHONPATH=src uvicorn mining_qa.mock_kb:app --host 127.0.0.1 --port 18081
```

另一个终端启动主 API：

```bash
KNOWLEDGE_BASE_URL=http://127.0.0.1:18081 \
API_KEYS=dev-local-key \
PYTHONPATH=src uvicorn mining_qa.api:app --host 127.0.0.1 --port 8000
```

自动回归测试：

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
KB_URL=http://127.0.0.1:18181 API_URL=http://127.0.0.1:18180 \
  PYTHONPATH=src .venv/bin/python scripts/run_kb_regression.py
KB_URL=http://127.0.0.1:18181 API_URL=http://127.0.0.1:18180 \
  PYTHONPATH=src .venv/bin/python scripts/run_api_regression.py
```

`scripts/evaluate_ann_recall.py` 只用于历史 v3/USEARCH 复现实验，不属于当前 v4 验收命令。

## 许可证与数据边界

计划采用双许可证路线：

- 社区版：AGPL-3.0
- 企业版：Commercial License

公开社区版只分发工具、schema、OCR/入库流程、接口和示例数据，不分发真实标准全文、OCR 后全文、预构建标准知识库或向量库。
