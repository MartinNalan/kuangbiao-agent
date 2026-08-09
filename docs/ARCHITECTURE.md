# Architecture

## 当前架构示意图

![geowiki 3.2.0 与 v4 检索运行时](SYSTEM_ARCHITECTURE_DIAGRAM.svg)

本文同时区分“已部署生产”和“本地候选”。应用版本为`3.2.0`，已部署的私有/云端生产知识与检索运行时仍为`v4-hybrid-fixed20-p1fix-t094-v1`；已通过独立本地验收的复测候选为`v4-hybrid-fixed20-structure-t096-v1`，Manifest SHA-256为`60086652d36e8f6ca6658c8f6305d2abefdd534fec9182d5516733bd3c015236`。当前T096工作树已修改T094导入闭包内的源码，不能直接重部署T094；回滚到T094必须使用T096部署前创建的完整`BACKUP_ID`，或独立冻结并通过哈希验证的T094发布包。T096公开Git边界已在本地提交`8ef6afab389c7b4c70943532bfc5fed2cb71e4e1`完成首轮冻结，但该提交尚未推送；本轮发布门禁补强仍是未提交本地修改，云端激活、服务重启和部署均未获授权。v3仅保留为更早的灾难恢复资产；当前两套v4运行时都不使用ANN或知识图谱。

发布身份分成三层：私有Runtime Manifest绑定知识资产和63文件Python导入闭包；外部部署审批v2再绑定完整Git commit、全部Git跟踪生产文件的规范化path+字节SHA-256 bundle，以及私有线上验收用例规范的SHA-256；线上验收通过后，离线且不可覆盖的`<deployment_id>.accepted.json` sidecar再绑定原pending部署记录、bundle、回滚Manifest、审批、用例套件、报告和request/trace审计。三层共同防止部署脚本、前端、依赖、验收问题集或其他非闭包对象绕过审批。切换前的远端门禁在服务仍运行时，以公开冻结的T094 Manifest/closure/corpus哈希验证健康身份、全资产和源码闭包，并创建含代码、`.env`、systemd、虚拟环境、完整旧Runtime资产及一致SQLite快照的自包含回滚包。远端还会拒绝bundle之外的旧源码；预检查只容许规范PEP 3147缓存，同步后删除全部生产缓存，将代码和`.venv`密封为root只读，仅允许服务写`data/`，再执行完整逐字节与依赖身份复核。不会用危险的递归`--delete`掩盖残留。只有包内文件、tar和SQLite均验证且磁盘余量满足时才允许停服；此后ERR、INT、TERM、HUP或未完成EXIT均进入一次性自动回滚并始终清理SSH ControlMaster。切换后的基础门禁沿实际`POST /api/evidence`路由验证Evidence 1.1 OpenAPI，但状态仍为`cutover_complete_pending_online_acceptance`；经审批哈希绑定的真实问题、配额和request/trace验证通过前不能标记“已发布”，离线sidecar生成后也不改写原pending记录。

示意图强调组件边界，综合研究分支的连线是逻辑摘要；实际浏览器路由在知识库检索前完成。直接查证进入 v4 fixed-20 检索，综合研究则先持久化异步任务再执行受控的逐文件检索。

T094把已接受的fixed-20检索算法抽取为包内生产模块，生产导入闭包不再触达历史A/B、Gold或旧T090/T092 Store；运行时Manifest对完整导入闭包逐文件哈希。T095从T094只读副本重建结构语料、检索叶、FTS、向量、row mapping和结构索引。T096复用这些T095知识资产，但用新的运行时身份绑定复测修复后的Evidence边界、私有引用注册表和完整Python导入闭包；它不原位改写T094或T095 Manifest。T092共享、版本化、失败关闭的`TechnicalSufficiencyDecision`语义保持不变，旧部署快照仍作为回滚路径保留。

## 1. 系统边界

```text
Browser / QA API client / downstream evidence client
  -> Nginx :80
  -> Public FastAPI + static SPA :18080
       -> Application SQLite
       -> Redis rate limiter
       -> DeepSeek-compatible chat API
       -> Private Knowledge API :18081
            -> v4 corpus SQLite
            -> independent FTS5 index
            -> production T094: 23,250 retrieval leaves
            -> production T094: 23,250 x 1024 Qwen document-vector matrix
            -> v4-only candidate staging SQLite
```

本地T096候选复用T095的156文档、3,645页、20,676内容单元和24,174个检索行，其中23,256个可检索并具有23,256×1,024的Qwen向量；这些数字不得解释为已经替换云端T094。

- 公网只访问 Nginx 和公共应用 API。
- `/knowledge/*` 只监听服务器回环地址，Nginx 对公网固定返回 404。
- 原始标准、PDF、OCR、语料数据库、FTS 和向量矩阵均为私有资产。
- 应用数据库与知识库分离，部署知识运行时不得覆盖账号、注册、会话、配额和反馈数据。

## 2. 前端与公共应用层

前端是由 FastAPI 同源提供的静态 SPA，负责：

- 邀请注册、登录、账号和用户 API Key 管理；
- 单一问答入口、歧义确认、会话历史和答案引用展示；
- 自动恢复仍在执行的异步综合研究任务；
- 标准目录、用量、反馈和管理员治理页面。

用户不再手工选择“普通/深度模式”。浏览器 Session 统一调用 `POST /api/ask`：明确问题直接查证；跨文件比较、完整性核验等复杂问题由后端自动创建异步研究任务。用户 API Key 调用 `/api/ask` 时继续保持同步答案合同；需要异步综合研究的外部客户端显式调用 `/api/research/tasks`。

下游 Agent 调用 `POST /api/evidence` 获取 Evidence Schema 1.1 结构化证据包。该接口不调用最终答案模型，不返回 `answer` 字段，也不允许调用者访问私有 `/knowledge/*`。`status=ready && answerable=true`是目标完整性的必要条件；无人值守组织规范结论还必须满足`manual_review_required=false`。`missing_evidence`非空、`target_coverage`存在必需目标未覆盖、证据不足或规范比较需要人工复核时，调用方必须停止自动裁决。

Evidence公开请求可以使用受验证的`standard_numbers`、成对`authority_refs`和同一直接父节点内的`clause_ranges`。这些是硬范围而非排名提示；与问题中明确标准/条款冲突时返回HTTP 409，未知字段和非法范围在进入检索前返回HTTP 422。响应通过`applied_filters`回显规范化后的实际范围，任何下游Agent都不得假定一个未回显的过滤已经生效。

`POST /api/evidence`和`POST /api/research/tasks`在应用SQLite中实现可选的24小时幂等合同。幂等记录以认证身份、端点和键哈希隔离，并绑定规范化请求体哈希；重放原响应不再次调用模型、扣留配额或创建/调度任务。同键异请求和仍在执行的并发重复都以HTTP 409失败关闭。数据库只保存`Idempotency-Key`的SHA-256，不保存键明文。

Evidence 的`session_id`只用于调用方关联和回显，不读取会话历史，也不保存可选择的澄清状态。下游 Agent 必须每次发送完整、独立的问题。与此不同，注册账号调用`/api/ask`时，`session_id`是持久化会话标识，服务端可以读取最近的用户问题辅助理解追问。

公共 API 负责：

- 浏览器 Session 或用户 API Key 鉴权；
- Redis/内存降级限流；
- 亚洲/上海时区下的配额预留、结算与退款；
- 会话、确认状态、研究任务和反馈持久化；
- 调用私有知识服务并只返回限长、可引用的证据；
- 通过共享证据生成层执行权威锚点、混合召回、候选合并、证据重排、缺口补检和充分性判断；
- `/api/ask` 在证据充分时组织答案，`/api/evidence` 在答案合成前返回结构化证据；
- 证据不足时停止作答或返回 `answerable=false`。

## 3. 统一问题处理流程

```text
Request
  -> authentication and strict request schema
  -> optional persisted idempotency claim or completed-response replay
  -> rate limit
  -> low-cost domain gate
       -> out of scope: fixed refusal, no retrieval and no quota use
  -> current question + at most 4 recent user questions
  -> DeepSeek structured question understanding
       -> typo correction / intent / slots / ambiguity / guarded retrieval plan
  -> deterministic QueryClassification and protected Schema validation
       -> clarification required: persist options and stop before retrieval
  -> browser-session automatic path selection
       -> direct verification: reserve 1 unit
       -> comprehensive research: reserve 3 units and create async task
     API-key /api/ask: retain synchronous answer contract
  -> private v4 retrieval and evidence review
       -> explicit standard + clause: deterministic paired leaf lookup
       -> document outline: governed single-document subtree enumeration
       -> ordinary question: hybrid candidate retrieval and evidence review
  -> /api/ask: grounded answer or insufficient-evidence result
     /api/evidence: governed evidence bundle without answer synthesis
  -> quota settlement, trace and optional bounded shadow observation
```

当前生产代码把固定输出 Schema 放在动态问题之前，以提高模型前缀缓存稳定性。QuestionResolver 默认同时生成问题理解和检索规划；当确定性完整性校验发现多组 AND 证据却没有独立检索变体时，系统才回退到专用 RetrievalPlanner。模型不可删除用户明确给出的标准号、文号、数值、矿种、业务事项和限定条件。

问题理解器和规划器只形成结构化检索目标，不先生成自由答案。模型记忆、训练数据或假设性结论不能替代知识库条款。

## 4. v4 私有知识与检索运行时

已部署生产T094固定到经过哈希验证的私有资产：

- 156 份文档；
- 3,645 个页面/非物理来源记录；
- 20,670 个内容单元；
- 23,250 个检索叶节点；
- 独立 FTS5 索引；
- 23,250 个 `qwen3.7-text-embedding` 1024 维持久化文档向量；
- v4-only 候选暂存数据库。

一次普通检索按固定架构执行：

```text
original / governed lexical and semantic query routes
  -> FTS5 document Top-30
  -> document-local lexical Top-50
  + exact-cosine dense Top-60 over the frozen Qwen matrix
  -> equal-weight reciprocal-rank fusion
  -> lexical Top-1 / dense Top-4 head admission protection
  -> governed structural reservation
  -> unchanged-order fill
  -> exactly 20 final evidence candidates
```

关键词和向量是并行路线，不是先后级联，也不取交集。查询 Embedding 使用独立短超时、最多一次重试、SHA-256 键控内存缓存和 single-flight 合并；向量调用失败时安全退回关键词路线。当前对 23,250 行矩阵执行精确余弦搜索，没有 ANN 索引，也没有知识图谱实体或关系参与召回。

本地T096候选的检索算法不变，复用T095的20,676个内容单元、24,174个检索行、23,256个可检索行、23,256行FTS、23,256×1,024向量和297个受治理结构节点。T096仍执行精确余弦，不引入ANN或知识图谱；本轮改变的是Evidence边界和运行源码闭包。当前不可变本地验收身份由Git忽略的最终Manifest `60086652...c015236`及验收记录确定，绑定63文件import closure `4344cd06...ef7578`；连续两次Manifest重放字节一致。进入闭包的源码发生变化后，该Manifest/closure哈希立即失效，不能继续被文档或部署配置引用。

T096没有继承T095的历史结论。发布门禁加固开始前，任务书绑定的候选基线曾在最终完整导入闭包下重新通过420/420扩展测试、401/401生产基线核心测试、默认零覆盖启动和40/40正式量化；当时量化覆盖70/70必需目标，错误标准替代0%，受控精确条款定位10/10，受控单文档结构完整性、唯一性和顺序各10/10，配额40/40，禁联网固定回归的P95墙钟175.349 ms、`knowledge_ms` 155.858 ms。随后新增的发布审批、备份、线上验收和生产审计导出门禁扩大了测试内容，因此420/401只能作为历史基线，不是当前未提交工作树或下一发布提交的最终计数。最终发布提交形成后必须重新冻结模块清单并实测，不得预填或沿用尚未运行的数字。真实问题及其标准/证据映射不进入公开源码或文档，公开记录只保留私有验收套件摘要和聚合指标。历史数值不代表云端状态或包含外部模型、查询Embedding调用的线上端到端性能，也不构成部署授权。

结构保留只补充同一表格、明确编号条款族或受控章节中的必要证据。父级导航节点不可直接引用，最终答案仍必须落到可引用的叶节点、条款、表格行或官方来源记录。用户明确给出已核验标准号和条款号时，内部使用成对`standard_no + clause_no`精确路由，绕过Embedding、FTS、RRF和MMR；缺少精确leaf时返回`snapshot_clause_absent`，不得用父条款或其他标准泛化替代。

T096复用的T095结构治理不会对正文执行全局“删除点后空格”。解析器只对行首结构编号候选进行受控规范化，例如将`C. 10`、全角点号和同类OCR形式归一为结构元数据`C.10`，随后再判定`heading`、`cross_reference`、`table`或`figure`角色。原始正文、原始哈希和可见引文保持不变，正文中的“参见C.15”只能形成交叉引用，不能伪造第二个标题节点。T096在这些只读私有资产之上重新绑定修复后的运行代码，不会原地修改T094生产资产。

## 5. 证据审查与回答

直接问答与结构化证据接口只有一套证据生成实现。问题理解、统一检索规划、权威锚点校验、检索、重排、最多一次缺口补检、来源裁剪和充分性判断均在共享层完成；不得为`/api/evidence`另建一套排序或证据规则。结构化来源包含可用的文档、内容单元和检索叶标识，以及标准号、条款、页码、短引文、检索路线和治理状态。

Evidence Schema 1.1把“存在条款级证据”和“全部证据目标完整”分成两个判断：

```text
auditable direct Source exists
  -> limitations.has_clause_level_evidence = true

all required target_id values covered after final Source filtering
and non-empty knowledge_snapshot
  -> status = ready, answerable = true
```

`has_clause_level_evidence=true`不能单独放行。`target_coverage`使用稳定的请求内`target_id`绑定最终`Source`，并保留成对的标准号/条款号引用、已覆盖来源索引和缺失引用。显示用中文标签不参与可靠绑定。

Schema 1.1保留旧`unit_id`的检索叶语义，同时新增明确的`retrieval_unit_id`和`content_unit_ids`：前者用于定位检索叶，后者用于追溯一个或多个真实内容单元。跨页或组合检索叶不要求两类ID相同。`ready`证据包的每个公开`Source`都必须具有文档ID、检索与内容定位、条款或路径、直接引文、可读正文、服务准入状态和现行/有效状态。未治理背景、元数据和不可读正文可用于内部发现或诊断，但必须在`ready`边界前剥离，不得混入公开`sources`。

证据引用不强制所有材料具有标准号：有编号文件使用`standard_no + clause_no/section_path`，无编号官方材料使用稳定`document_id + clause_no/section_path`。两类合同都要求“文档定位＋内部位置定位”；标题、URL或引文不能单独覆盖目标。公开`authority_refs`仍只表达有编号文件的成对精确范围，不为无编号材料伪造编号。真实无编号定位保存在Git忽略的私有reference registry中，公开规划器只使用语义别名。T096 registry治理2个别名、4个引用，并与Manifest、corpus和retrieval快照双向绑定；准确哈希从当前Manifest/响应读取，任何缺失、重复、数量或哈希漂移都在检索前失败关闭。

最小`knowledge_snapshot`必须由Knowledge Service原样声明非空的`evidence_runtime_id`、`corpus_snapshot_id`和`evidence_contract_version="1.1"`；Agent不得推断、补写或覆盖合同版本。扩展字段继续绑定`runtime_manifest_sha256`、应用版本、资产和算法快照、retrieval/FTS/vector/structure各自的build ID与SHA-256、确定性决策版本与SHA-256、运行时import closure SHA-256，以及`private_reference_registry_sha256`。没有参与当前运行时的资产字段可以为空，T096参与的结构和私有引用等资产必须非空。任一轮缺少最小字段、返回未知版本，或同一证据包的runtime/corpus/contract payload不一致，都必须在结论生成前失败关闭并报告决策完整性错误。

`request_id`由公共API生成，`trace_id`由Agent/检索审计生成；两者共同写入响应、usage和trace，使一次调用可双向追溯。内部trace同时记录领域门版本与原因、权威锚点、实际生效过滤、目标与最终来源映射、不足原因、结构异常、知识快照及阶段耗时；公网响应只暴露脱敏合同字段，不记录或返回密钥。`request_id`和`trace_id`都不是幂等键；幂等只接受调用方单独提供的`Idempotency-Key`，重放保留原始request/trace ID。

Evidence不足原因通过脱敏`reason_codes`区分文档缺失、精确条款缺失、召回缺失、目标映射失败、结构不完整、治理阻断、规划/重排错误、知识服务不可用、决策完整性错误和同步检索无法证明全库穷尽。公共Ask/Evidence读主链对所有这些状态都保持无副作用：不隐式联网、不写候选、不创建持久化缺口任务。快照确认文档或条款缺失时返回`supplement_snapshot`治理建议；其他错误进入对应的检索、结构、治理、重试或异步研究建议通道。`recommended_action`以`code/method/reason_codes/message/endpoint/blocking`给出下一安全动作，但不会替调用方自动执行；持久化补库只能由另行授权且具备独立幂等合同的治理工作流创建。

`evidence_relations`在最终Source索引空间内表达证据关系：`supports`来自已审计target覆盖，`limits/exception`来自受治理目标角色。`conflicts`只接受完整审批的证明：必须绑定当前corpus快照，具有证明ID、审批状态、比较维度和至少两个独立适用范围侧；每个引用还要同时通过规范位置与不可变资产的双定位，并校验`quote_sha256`，唯一绑定到当前最终可审计Source。原始`governed=true`只是传输标记，不具备单独放行效力；候选池旧索引、自称最终索引、关键词接近、措辞不同或模型推断都不能生成冲突边。每个冲突侧分别保留Source索引、适用范围和条件。

显式跨规范比较同时使用保守的`norm_comparison_status`。只有确定性证据能够证明同一比较维度、适用范围和条件下等价时才返回`equivalent`；存在实质冲突或无法证明等价时返回`conflict_or_uncertain`并设置`manual_review_required=true`。任何已证明的`conflicts`关系同样强制人工复核。证据目标可能已经完整而比较仍需人工裁决，因此人工复核信号独立于`ready`状态。

搜到相关文件不等于已经回答问题。系统在生成答案前检查：

- 是否命中具体条款、表格行或明确的官方程序材料；
- 是否覆盖主体、条件、行为、后果和例外；
- 是否遗漏“但是”“除外”“情节严重”等限制；
- 是否需要组合引用多个文件；
- 文件是否现行、可回答以及是否仅为解读材料；
- 数值、单位、方向、表头和表注是否完整。

复杂问题可以调用 DeepSeek 做受约束的证据审查，但模型看不到检索路线分数来替代证据判断。最终自然语言只能使用保留证据中的事实；证据不足时返回 `insufficient_evidence`，不得用模型记忆补写规范原文。

《矿产资源储量技术标准解读300问》可以作为解读材料补充说明，但必须明确标注来源，并服从现行法律、行政法规、政策文件和技术标准原文。

## 6. 异步综合研究

综合研究用于跨文件比较、完整性核验、复杂条件链和成套文件审查：

```text
persisted task
  -> shared QueryClassification and clarification state
  -> governed candidate-corpus enumeration
  -> per-document bounded retrieval
  -> AND evidence-group validation
  -> small-batch structured fact extraction
  -> comparison matrix, citations, coverage and KB snapshot
```

网页由统一入口自动进入该流程并轮询任务；显式研究 API 仍供兼容客户端使用。新任务消费 3 个配额单位，排队阶段取消或系统失败会退款。研究模式可以扩大候选范围和审查深度，但不能重新解释或丢弃已确认的用户条件。

## 7. 应用数据与治理

应用数据库采用 SQLite WAL，存储用户、密码哈希、邀请、邮箱验证码、会话、API Key、每日配额、会话消息、研究任务、反馈和领域词典治理记录。密码使用 `scrypt`；会话令牌、邀请码、验证码和 API Key 不保存明文。

候选材料、联网发现和 OCR 结果必须先进入候选暂存和人工审核，不能直接进入可回答语料。领域词典同样采用候选、预览、正反例校验和管理员批准后原子发布的流程。

账号数据库、运行日志、领域词典运行文件、候选库和知识运行资产全部位于 Git 忽略的私有数据目录。

## 8. OCR 与联网补充

OCR 用于图片型 PDF、扫描件、官方视觉预览和复杂表格，只作为后台治理流程，不阻塞普通问答。OCR 置信度只能作为风险信号，不能直接认定原文错误；修订必须有可见页面、正式全文或人工核验版面作为依据。

同步联网补充默认关闭。启用时也只允许从白名单官方来源取得可审计文本或元数据；元数据不能冒充条款正文。无法获得正文时，应记录知识缺口或候选任务，不生成条款级结论。

## 9. 模型服务

- DeepSeek OpenAI-compatible API：问题理解、必要时的独立规划、复杂证据审查和答案组织。
- DashScope/Qwen：查询 Embedding；文档向量已经持久化，不在每次请求中重建。
- 模型配置和密钥只存在 `.env`/云端环境，不记录在日志、报告或 Git。
- 固定 Schema 前缀、有限 Token 预算、确定性校验和功能开关用于控制成本及回滚。

## 10. 生产部署与回滚

当前单机部署为：

- Nginx：公网 80；
- QA API 和 SPA：`127.0.0.1:18080`；
- 私有 Knowledge API：`127.0.0.1:18081`；
- Redis：限流；
- 应用目录：`/opt/geowiki`。

v4 代码或运行时更新只允许使用带显式profile的安全模板。`bash scripts/deploy_v4_cloud.sh preflight t096`只做本地资产/闭包验证，不读取`.cloud.env`、不连接服务器也不改变部署状态；生产切换必须另行获得授权，并使用`deploy t096 --confirm-t096-production-cutover --approval-file <path>`。不可变Manifest不承载事后审批；独立审批记录以`runtime_manifest_sha256`绑定已验收身份，并明确部署、云端激活和服务重启三项动作及有效期。审批前的远端依赖摘要只能通过另行授权的只读`inspect-dependencies t096 --confirm-read-only-remote-inspection`取得；它只输出规范摘要。审批同时绑定该摘要，正式切换禁止联网安装依赖，并在备份前、代码/`.venv`密封后和启服前复核现有venv。审批文件不得进入Git，脚本在读取云凭据前验证，并在停服前和启服前重复验证相同审批记录；部署记录只保留其SHA-256。第一次远端切换操作以root原子取得全局锁并永久消费审批。显式回滚还必须提供独立保存的部署记录SHA-256，并从原发布的clean checkout运行；原commit、bundle、审批、回滚Manifest与关键helper身份在取锁前、取锁后及停服前重复绑定核对。该流程在回滚包内保留旧`.env`，现场激活和恢复均用no-follow稳定读取、`O_EXCL`临时文件和原子替换，最终权限为`root:kuangbiao 0640`。停服后和公共API启服前对应用库、候选库生成并比较确定性的schema/typed-row逻辑身份，允许变化白名单为空。远端预加载通过后依次重启知识服务和公共API；失败时恢复代码、环境和旧corpus。发布后先形成不可变pending部署记录；线上套件和trace核验通过后，`validate_t096_online_acceptance.py --promote-deployment-record`完全离线创建不可覆盖的accepted sidecar，原pending记录永久不变。当前GeoWiki云端Python为3.10，`src/sitecustomize.py`只补齐该版本缺少的标准库`enum.StrEnum`。

线上验收采用固定的六阶段状态机：`validate-only → begin → 唯一execute → finish → finalize → promote`。`begin/finish`必须从已批准bundle内的`/opt/geowiki/scripts/export_t096_production_audit.py`运行，部署记录与bundle companion固定为`/opt/geowiki/data/deployments/<deployment_id>.*`，不能从任意工作副本或改名路径执行。`begin`在唯一网络执行前固定日志前缀、候选/补库状态及正式Runtime状态；`finish`只接受外部保存的部署记录、window和pending report SHA-256，随后生成Trace Audit v2及usage/retrieval/state三份脱敏导出。正式Runtime状态不是单一corpus文件哈希，而是对Manifest声明的全部正式资产逐文件验证后的聚合身份，corpus另行独立校验。`finalize/promote`不联网，promotion还必须接收外部保存的原pending部署记录SHA-256和accepted report SHA-256，并只在固定路径原子创建`<deployment_id>.accepted.json`。如果生产导出器、权威日志、固定路径、外部SHA锚或任一Manifest资产不可验证，验收即阻塞；人工填写trace、根据客户端响应反推或重放问题都不能替代该证据链。

本文件中的T096是已通过本地验收的候选，不代表发布授权，也未部署。T094仍是私有/云端生产身份，但不是当前T096工作树中可直接操作的回滚profile：当前源码与T094固定导入闭包不相容，`preflight t094`应当失败，不能绕过校验执行`deploy t094`。真实回滚只能通过T096部署前创建并验证的完整`rollback BACKUP_ID --deployment-record-sha256 SHA256`恢复，或改用独立冻结、哈希验证的T094发布代码包。T096公开Git边界首轮冻结时，运行闭包文件全部被Git跟踪且`preflight t096`通过；本轮仍未提交的发布门禁补强必须在新的发布提交形成后重跑preflight和完整回归，不能沿用首轮结果。私有/实验文件仍保持在公开边界之外。部署命令还要求Git跟踪的生产范围相对HEAD和索引均无修改。只有另行批准提交、发布和云端动作并通过发布前回归后，才可把本地候选复制到云端；在此之前不得将T096数量解释为线上实时状态。

`scripts/sync_cloud.sh` 是旧 v3 bootstrap，可能恢复 v3 数据、ANN 和旧环境，不得用于当前 v4 的日常部署。

## 11. 历史组件说明

仓库仍保留 v3 SQLite KG、USEARCH ANN、`text-embedding-v4`、旧双模式前端和相关实验脚本，以支持历史回归或紧急回滚。它们不是当前生产实现。历史发布说明和实验报告应按其当时快照阅读，不应据此判断现行服务是否启用了 ANN、KG 或人工模式选择。
