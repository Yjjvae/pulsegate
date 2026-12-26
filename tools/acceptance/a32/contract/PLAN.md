# PulseGate A3.2 — 离线验收合同 v2（未执行真实业务）

> 后续可复用修订（不改变下文 70 项请求、状态码或附件判定）：仅在本次隔离、空白、合成测试 DB 中，
> 核对 Redmine 6.1.7 默认 Non member 的 17 项权限及真实 action 映射，再精确移除
> add_issues、add_issue_notes、add_messages 三项，读回 14 项、Anonymous 12 项原样不变并核对
> fresh writer/viewer 的 global create/upload/add 权限；之后独立只读 SQL 再核。不得在真实项目或已有 DB
> 中使用该合成 seed。原同一 fresh seed 的 4 browser + 70 API 是完整流程目标；单独获批的 fresh fixture
> API-only 证据只证明该 70 项，不得拼接不同 seed 的 browser 历史证据冒充完整 A3.2。
> 下面的环境/历史计划是原始合同背景，不是下一次运行的已验身份或授权。


## 范围与已知状态

这是独立的、可审计的 **纯数据/判读** 候选，不是产品补丁，不是已有 A3.1 V9/V10 的恢复件，不包含可执行 Docker/Rails seed、HTTP transport、浏览器控制或凭据。只能在 Python 标准库运行单测，不能据此宣称 Redmine 实际通过。独立云工作区仅有历史 V6 副本；V9/V10 源工具尚未从 WSL 同步，绝不把 V6 当后来实测版本使用。

主线 `2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c`（A3.0 合入、post-CI 成功），原 `docs/acceptance-plan.md` A3.1/A3.2 顺序不变。历史 WSL V9 已真实完成直连及代理两套正向登录、创建、查询、修改、关闭、独立 SQL、CSS，40 业务请求/44 完整 HTTP；其后停机探测整体 deadline 失败，38 个 Redmine、20 个网关历史请求 ID 未取得完整关联日志。V10 独立新 seed 后完成恢复与新日志（40 完整 HTTP、真实 connect 5.004947s 超时、503 no healthy upstream、同一 app CID 重启，33 个新关联收据，6 SQL 快照均同一 seed row，业务 CRUD 0），不能补接旧写日志。V9/V10 已安全清理并双审，原归档 SHA 各为 `e5da6a242248997490edccefef9c26fcbc3e4b56a66d02ecedd854e9f3af893c` / `77a41b750bbed723bbb2bcd9fa3a4d72e02a1dd2c2624f4b3c26b97b43627a42`。真实浏览器、正式回环/SSH 访问及双副本基础切换仍不由这些自动 HTTP 结果证明。A3.1 真实浏览器准备由另一独立子任务负责。

A3.2 本候选覆盖权限、登录刷新退出的浏览器事件合同、筛选翻页、非法输入、资源不存在、附件。**不重复 V9 正向 issue CRUD，也不将 V9 历史证据冒认为新 A3.2 运行**；如果最终完整 A3.2 需要当前同一环境的正向新增/改/关，另行按原 A3.2 章明确批准再补。真正 A3.1 prerequisite、真实浏览器、实际适配器、日志关联和当前同环境 direct/proxy 均未验。任何纯合成成功始终输出 `actual_A3_2_pass=false` / `actual_browser_A3_2_pass=false`。

## 固定源与部署前门（未来另审、另授权）

- `SOURCE-LOCK.json` 锁 GitHub 公开 exact commit、tree、实际 `git archive --format=tar <commit>` SHA256 和官方镜像引用。ECS 将从公开 GitHub 获取确切提交并逐项核验，不能仅 `git pull` latest 或把不同树当同源。未入库脚本/锁走用户批准的官方控制台 OSS 临时非敏感文件通道；**不传项目源码、旧 V6 包、WSL SSH key、业务数据或私密运行目录**。上传前后精确清单和所有权，临时文件在回收后删除。无需用户 PC。
- 先真正通过已批准的 A3.1 云端前门（同版本且经独立审查的 transport、安全 seed、真实浏览器/网关路径；双副本缺口单独记录和处理）。ECS 当前停机，之前新 SSH 会话证实 `pulsegate` uid/gid1000 加 supplementary group121 可访问既有 Docker socket，Server29.1.3 / Compose2.40.3；Docker 组具 root-equivalent 权限，只用原合法入口，不 chmod/socket ACL、sudoers、TCP daemon、代理外网发布或加权。下一次仍必须实际确认实例身份、daemon、所用用户、现有容器、平台/镜像/实际二进制、资源及无旧本次对象冲突。
- 只用新唯一 `a32-<16hex>` 项目、隔离专属网络/卷，独立新 PostgreSQL18.7 DB，没有真实账号/业务/生产域名。默认沿用已实际通过的 V9/V10 无发布端口、internal isolated bridge、固定 peer 客户端，现有容器完全不改；真实 browser 的合法 loopback/tunnel 方案须另审并复用其已实证路径而非假装该内部 transport 是浏览器。每个正/负入口同逻辑 origin 和明确 direct/proxy 实际 peer，网关 Redis OFF、配置/ELF/version 实证、实际 Redmine6.1.7.stable 和 PG18.7 实证。固定镜像 index 不代替实际 linux/amd64 image ID、server version。新建 DB/seed 只在完整 actual CID/network/volume/owner gate 后；Ruby 语法实际 `ruby -c`、freshness、唯一 seed、安全 phase 错误码，标准单一 `SECRET_KEY_BASE` 从容器创建时传入，禁止旧 alias 独立 exec boot 缺陷；真实 settings DB+getter 读回，不改变 Rails CSRF、鉴权、host 或权限保护。
- 未来实现以 `fixture_spec` 为**唯一**合成设计，Rails default loader/Manager 工作流/Active 状态与 tracker/status 按官方固定源码和实际 DB 取值，再创建非 admin writer、非 admin viewer（专用角色 permission **恰** view_issues；私有项目无隐式授权）。不输出凭据、密码、token、授权头或原始异常。实际 seed 需独立严格核验全部项目/8 issue/6 membership/两个账户/目标角色/缺失 issue ID 独立不存在。使用四私有项目：direct/shared、direct/restricted、proxy/shared、proxy/restricted；共享项目各2 open+1 closed、受限各1 open。writer 四项目 Manager，viewer 仅两个共享项目；不同入口 distinct 合成业务 ID，隔离写副作用。
- 每实际请求显式 HTTP/1.1、已知 Content-Length，正确完整消费 response，documented logical Host/Origin/Referer、Cookie/CSRF；无伪造 forwarded header 或重写跨 origin Location。请求用 GET/POST/PUT，不能假装网关支持 wire PATCH/unknown chunked request/WebSocket。层次分离：应用 JSON API 用明确合成 Basic 凭据（真实授权，不借 Cookie），浏览器用 fresh cookie jar 和真实表单进程。GET /users/current 可能返回 API key，**绝不**保留 raw JSON；API 凭据、Cookie、CSRF、上传 token、包含它们的请求正文均仅短暂内存，禁止出现在 argv/env 日志、stdout 或报告。bad credential 只用一对新不存在的合成账号/口令，不影响真实账户。
- `snapshot_sql` 只能在验证本次 DB 完整 CID、image、version、owner identity 且 seed 成功后，用新连接在显式 read-only transaction 运行；整个一次性 DB 的项目、工单、成员、附件、journal/detail 均按固定列投影对账；工单仅核 ID/项目/作者/tracker/status/is_closed/is_private/subject/description/lock_version/updated_on（不覆盖其他工单列）；用户/角色只投影两指定合成 ID 与固定安全字段；project status/模块、role issues_visibility、无关联 member 行以及其他未投影表/列不在该 SQL oracle，独立 actual seed/权限/模块身份与副作用检查须由真实 runner 补证，不能称全库零变化。任何 schema/ID/额外字段/未证明 owner 拒绝。所有输入响应原始 bytes、headers、API metadata/持久化行在内存临时做精确比较，只持久化允许名单枚举/合成 ID、状态、唯一 RID、匹配布尔、合成快照 SHA/count、附件字节数 SHA；不输出 body/secret/真实用户。异常时仅固定 code/type/phase，不保存 raw stack、message、SQL、body。网络未知/超时/截断/写响应不确定，先只读复查，不重放、不改 gate；清理只精确本次确认 owner 的容器/卷/网并复核既有资源不变，未知身份则停止人工协调。

## 预锁 API 矩阵：每入口 35 个请求，共 70

`build_cases` 每入口 21 个固定、顺序锁定的请求；每个响应都独立真实 transport/framing、实际 RID、前后 read-only SQL：
- writer、viewer /users/current 各200，匿名及错误合成身份401（Basic challenge）；writer 可读共享和受限；viewer 同私有共享项目可读，受限项目403；viewer PUT 改、POST 创建403。
- writer 资源不存在404；缺 subject 的 POST、空 subject 的 PUT 均422 且 exact semantic JSON `{"errors":["Subject cannot be blank"]}`，保存的指定业务投影、状态、锁版本、journal、附件均不变。
- viewer 对明确共享项目、`status_id=*`、`sort=id:asc` page size1 的 offset0/1/2/3，逐个 exact IDs/字段（包含最后空页）、total_count/limit/offset；仅 open 过滤，以及 UTF-8 subject 子串 `~筛选甲`，完整语义比对。不随意接受部分数据或未知响应。
- writer 错上传媒体406，viewer 权限不足上传403；二者前后 SQL 全等，无新附件。
- 其后每入口两套各7请求附件（共享、受限），在原 prelocked 顺序中分别使用固定 32768 字节不同二进制/UTF-8 标记文件。writer raw `POST /uploads.json?filename=...&content_type=application/octet-stream`、实际 `Content-Type: application/octet-stream`、201，内存核真实 `id.digest` token 与 SHA256、唯一新未绑定 SQL attachment row；一次 `PUT /issues/id.json` 包含 uploads token、filename、content_type、description，204 完整空正文；前后精确附件绑定/author/project、只新增一个对应 attachment journal/detail、其他已投影的工单业务字段不变，仅目标更新时间/lock monotonic 可变化；不凭猜测规定内部更新次数。未知 PUT outcome 不重试；必须独立 SQL 复查。
- writer metadata `GET /attachments/id.json` 及 download200，metadata exact filename/size/type/author/description 及固定逻辑同源 content_url，拒绝重定向与外站；下载完整精确 bytes+SHA256+Content-Disposition attachment/filename、CL 或 chunked 完整 framing。viewer 共享附件 metadata/download200 exact，受限 metadata403 空正文、download403 HTML 无受限 subject/description、载荷、下载 disposition；wrong filename404 无泄漏。所有 read/denial SQL 指定投影完全不变。所有 viewer 成功和失败响应都扫描两受限项目的固定合成 subject、description 和附件唯一标记前缀；JSON 递归解析 Unicode 字符串与 HTML entity、HTML 文本解码及二进制原始字节均核，拒绝受限标记泄漏（这是有限合成标记检测，不是任意隐私漏洞的完全证明）；允许的附件仍必须实际完整逐字节一致。证据快照深复制、合成 ID map 独立冻结，外部 caller 后改对象不得改 oracle expected/历史收据。
- 每入口预期 21 成功 + 14 预期拒绝（含401/403/404/406/422）；总70，终态8工单、4附件、4 journal/4 detail；新增/删除/主题/状态业务变更0，4次 attachment link mutation（PUT，单列，不能误称没有写入）。顺序 direct 全过后才 proxy；入口数据同构但 ID 不同，禁止搬用前门成功样本填空。

## 浏览器合同（独立真实入口将来验）

`a32_browser_contract.py` 仅判读 allowlist 事件，不启动浏览器、不登录；计划所有直连/代理 writer/viewer 会话和 viewer visibility 先在同一 fresh seed、零附件/journal 状态完成，随后才进入完整 API 矩阵，API 正向附件变更后不得复用该 seed 验证门。每入口 writer/viewer 各8条：未登录访问 /my/account 302 to /login，安全解析 actual Location（唯一 back_url 精确逻辑 origin+/my/account）；显式新导航到无 query 的 /login 而非自动跟随带 back_url 的登录，真实 form+CSRF；POST /login 正常同源302 /my/page（无 query）；账号页实际身份；刷新仍登录；GET logout 确认 form；真实 CSRF POST /logout 302 /（无 query）；退出后 fresh protected 请求302 /login 且唯一 back_url 精确同 origin+/my/account、不再认证。实际 adapter 必须用 project_location 对原 Location（内存）核 scheme/authority/path/query，禁止跨域、额外/重复/错误 back_url、用户信息、fragment；仅安全路径和固定 query enum，禁止输出实际 raw URL。所有请求 query absent 明确核实。检查实际网络事件、正确 Cookie session（只布尔）、没有用 Basic/API key绕过、same-origin、真实 RID、前后业务 SQL 不变。在每入口 viewer 的登录—退出期间另两条：共享工单页面200 真实 DOM 字段、受限页面403 无受限正文，身份仍 viewer。DOM 内容用同一有限合成标记检查器并核已知字段；原始 browser response/headers/trace 不归档含 Cookie、token 或密码，安全 event 同步匹配真实 Redmine Started/Completed、代理 access（direct 无代理日志）+唯一 RID、method/path/status 等，单独核真实 DOM 与 peer。由于各函数局部核 RID，未来 live orchestration 必须再核跨会话/各入口/浏览器与 API **全局**唯一且覆盖；不得伪造事件或用 Python form client 冒认为真实浏览器。

## 真实报告与风险范围

Oracle 每次仅在 exact case、transport peer、route、完整 framing/实际 body/metadata、独立前后 SQL 全通过时生成受限收据；错误立即停，不跳条、不补造。未来 actual adapter 必须与每次执行当场安全对账：预锁/实际尝试数、成功、预期拒绝、transport error、timeout、truncation、HTTP/semantic mismatch、SQL mismatch、未执行数、未知写入，失败与未执行不能计作通过。跨所有 case 真实新 Redmine ReqID 与代理 access 对账必须有实际收据（错误状态也不能只由客户端猜测）；日志早分段收集，避免尾部失败丢失。Oracle 本身不连接 DB/HTTP 或生成这类真实收据。后续具体 live runner、真实 seed、actual browser/transport、权限、timeout/cancel、包转移、日志关联、cleanup 及独占整体预算必须独立冻结/复审后才可在获批准窗口运行。默认 55min outer、45min runner 含3min cleanup 只是原 A3.1 使用窗口经验，本离线合同不承诺实际 A3.2 预算或启动 ECS。

**本次执行仅** `python3 -B -m unittest -v test_a32.py` 合成负例与全矩阵 oracle 测试、Python3.10 AST；无真实浏览器、Docker、DB、HTTP、ECS、Windows、生产。unit test 不是业务 PASS，不合入、不推送、不继续 A3.3/A4。

## 固定来源

- Redmine 官方 [REST API](https://www.redmine.org/projects/redmine/wiki/Rest_api)、[Issues](https://www.redmine.org/projects/redmine/wiki/Rest_Issues)、[Attachments](https://www.redmine.org/projects/redmine/wiki/Rest_Attachments)，以固定6.1.7源码为具体状态/权限判据。见 SOURCE-LOCK 的本地官方源参考文件哈希。
- Redmine `app/controllers/issues_controller.rb:26–29,151–178,198–240` API/写入；`application_controller.rb:76–83,234–239,299–319,337–339,418–429,596–623,786–806` API null session,401/403/404,204/422；`test/integration/api_test/issues_test.rb:765–773,1010–1017` 业务校验；`app/models/issue_query.rb:220`、`app/models/query.rb:745–755` UTF8 filter；`app/views/issues/index.api.rsb` actual fields。
- `app/controllers/attachments_controller.rb:20–37,72–83,100–126,206–214,279–281,291–311`; `app/models/attachment.rb:133–163,313–324` SHA+token; `app/views/attachments/upload.api.rsb`、`app/helpers/attachments_helper.rb:75–93` metadata; `lib/plugins/acts_as_attachable/lib/acts_as_attachable.rb:116–145` attach; `app/models/issue.rb:1948–1951`, `app/models/journal.rb:249–257` journal; `lib/redmine/preparation.rb:63–71` upload permission; `app/models/role.rb:21–32` YAML permissions. `account_controller.rb:46–53` and `config/routes.rb:29` actual logout POST, not client cookie deletion.
- Fixed Redmine6.1.7 official release tar was previously independently checked SHA256607d24bcbcb44665d3423ec214818150a61167c1d4e1a0d2b5ec020d766a85e3 and exact `6.1.7.stable`; Docker image entrypoint source fixed by official Docker library commit `c229a8c0288d216262008de9e8400b4ca38e02b3`, Rails7.2.4. Historical fixes: standard SECRET_KEY_BASE for independent runner, literal HTML CRLF/CR then exactly one ignored leading LF in textarea (no strip), explicit stopped-health short connect vs worker absolute deadline. None are new product changes in this A3.2 pure contract.
