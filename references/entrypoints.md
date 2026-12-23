# 入口与参数详表

> `SKILL.md` 的路由表决定**走哪条**，本文件给**每条怎么调**。只在需要具体参数时读本文件。
>
> 约定：`$SkillRoot` = 本 skill 根目录；`$Workspace` = 含 `config.toml` 的工作区。入口统一按“显式 `--config` / `-Workspace` → 当前目录 → `WECHAT_DIARY_WORKSPACE` 指向的目录”发现 `config.toml`。显式路径是硬约束，写错时不会降级到 CWD 或环境变量；只有完整导出的显式目标允许配置尚不存在，以便从模板创建并进入首启引导。全部落空时直接报错并列出探测路径，不会静默使用默认配置。

## 0. 共同前提与常见坑

只收「跑流程会踩到」的运行事实。工程规格、版本考据、待办不在此处。

**文件附件默认随导出保存**：daily、bulk、补跑、按需都默认保存本机可核验的文件；配置总开关与只读来源见 [文件附件](file-attachments.md)。按需本次关闭用 §3 的 `--no-files`，缺失附件不阻断默认导出。

**API 服务（路径 ①③ 的硬前提）**

- WeFlow 必须在跑，且**手动开过一次**「设置 → API 服务」。
- **Access Token 必须固定为非空**。「清空 token」那条路有 bug：UI 提示「已清除、允许无鉴权访问」，但服务仍返回 401，重启软件和 API 都无效。
- **token 改动不热更**，改完要**重启 WeFlow 的 API 服务**才生效。
- 症状不明先跑 `doctor.py`（§4）——它会区分「服务不通」和「服务通但读不到数据」。

**平台型会话默认不导出**

`[daily_export].skip_official_accounts` 默认 `true`，`gh_` 公众号、`@openim` 企业微信与 `@opencustomerservicemsg` 客服会话连请求都不发。**产物里没有这些会话是预期行为，不是漏导。**

**配置排除的会话默认不导出**

`[daily_export].excluded_session_usernames` 按会话 username/wxid 精确匹配。daily 与 bulk 会在消息请求前跳过；按需导出显式点名时默认中文拒绝，只有本次命令明确给 `--allow-excluded-session` 才旁路。名单只放本机 `config.toml`，不要写进公开仓。

**手工调 API 排障时：日期参数只认 `YYYYMMDD`**

传 `2026-06-01` 这种带连字符的格式会被**静默忽略并返回全量历史**，不报错也不告警。CLI 内部已归一化，只有你自己直接调接口时要注意——否则会把「全量」误读成「过滤失效」，或反过来误判 CLI 漏数据。

**导出会话的目录名带类型前缀**

`{私聊|群聊}_<会话名>[_<日期>]`。类型前缀仍是命名契约，参与新会话建目录、多目录名称匹配和日常按名退路，别在中途重命名；单日归档身份由 wxid 与文件名日期决定。
会话名优先取 `/contacts` 名册的当前 `displayName`（群聊同样适用）；名册没有该 username 时回退 `/sessions.displayName`，再缺失才用 wxid。

**同一时间只在一个工作区跑完整导出**（路径 ① 会归档轮转 live roots）。

**媒体模式的卡片标题与历史修复**

WeFlow 在 `media=1` 时可能把 `content` / `parsedContent` 替换成预渲染标签。mapper 对 appmsg（引用除外）优先解析 `rawContent` XML，再回退 `content` XML；兼容群聊的发送者前缀。不要关闭 media 来取标题，媒体本地化仍需要它。位置优先读取 XML 地址；文本、引用正文与撤回提示继续使用 `content`。

appmsg XML 末尾 NUL、包进 `<msg>` 的错位 XML 声明、XML 1.0 非法字符引用会造成解析失败，切换 media 模式不能修复这些载荷。parser 先按原样解析，失败才去掉 XML 1.0 禁止的字符/引用及错位声明后重试；合法 XML 的结果保持不变，CDATA、注释与普通处理指令中的字面引用/声明不被误删。缺标签、未知实体等其他坏结构仍降级占位，不猜正文。对应回归见 `tests/test_weflow_api_appmsg.py`。

已有 canonical raw 没有原始 XML；只跑 §2 不会找回丢失标题。需要恢复时先向新的独立输出根重导 raw，再按 §5 的整批护栏审查摄取；API 同代共同消息内容变化会要求人工确认 incoming 更新，严格子集与时间水位倒退仍不可强制放行。复用批量输出根时，`--replan` 只重做规划，重导已完成块需要 `--force`。

仅恢复裸标签的 content 时，优先使用 §11 的定点回填，保留已有图片补数和语音转写；上面的重导路线仍可用于需要刷新整个快照的情况。

## 1. 日常完整导出 `run_daily_export.ps1`

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "$SkillRoot\scripts\run_daily_export.ps1" -Workspace "$Workspace" -NoPause
```

| 参数 | 说明 |
|---|---|
| `-Workspace` | 工作区路径。决定 config、`.runlog/`、`.export-state.json` 的落点 |
| `-NoPause` | 结尾不等回车。**Agent 调用必须带**，否则会挂住 |

配置了 `[moments_comment_images].script` 时，每日朋友圈会自动补评论配图，规则见 §8「朋友圈评论配图」。只想跳过一次，直接运行同名的 Python 入口并加 `--skip-comment-images`。

前提：WeFlow 正在运行且已启用 API 服务。会归档轮转 live roots——**同一时间只在一个工作区跑**。

**退出码**：`0` = 全部成功。非 `0` 有两种，看控制台措辞区分：

- `Daily export completed with warnings.` → 整轮走完了，但**有阶段失败被跳过**。
- `FAILED before export completed` → 导出没走完，产物不完整。

⚠️ **「with warnings」不等于「只是朋友圈失败」。** 失败清单里可能包含**几十个聊天会话**，也可能 sidecar 产出为 0。判断产物是否够用，**看控制台打印的实际计数**（`Diary processed files: N`、各类 sidecar 计数）和失败项清单，**不要凭「completed」三个字就假定聊天记录完整**。

单会话失败只隔离它自己，不中断其余会话；失败记进工作区根 `.export-state.json`，连续多个导出日失败会在收尾列出待审查清单。群成员名册首次读取失败会先冷却 20 秒重试（总计最多 3 次请求，成功路径不等待）；重试耗尽也不算整会话失败：消息仍会落盘，发送者名称依次退到同一群既有 canonical raw 的最后已知名字、contacts，真的都没有才显示 wxid；控制台和失败 marker 只列最终降级，末尾降级数与健康信号也只统计重试耗尽的群。精确的“消息数据库未找到”只有在会话至少一年无活动且归档 raw 从未出现该 wxid 时才进入 `noLocalRecords`；证据不足仍按真失败。

## 2. 处理已有 raw `process_existing_raw.py`

不启动 WeFlow、不联网，只消费已经在盘上的 raw。

```powershell
python "$SkillRoot\scripts\process_existing_raw.py" --raw-root <raw目录> --day <yyyy-mm-dd> --require-day
```

| 参数 | 说明 |
|---|---|
| `--raw-root` | 已有的 raw 根。省略则用 config `[paths].raw` |
| `--day` | 交给下游 skill 的日期。单一日期后缀的 raw 可自动推断 |
| `--require-day` | 推断不出唯一日期时直接失败，而不是猜。**批量/多日 raw 建议带上** |
| `--skip-voice-fallback` | 跳过 `[daily_export].voice_fallback_script` |
| `--config` | 配置文件路径 |

若当前 processed 非空，会先整树合并进归档，再从现存 raw 重建 diary 与 sidecar。不读取保留账本，不按保留状态跳过输入或输出。**raw 原样保留、不轮转。** manual 后端使用同一流程。

## 3. 按需导出 `export_on_demand.py`

跨天 localId 撞号的自动拆段、语音持久缓存拒挂与三条链路计数口径见 [API 媒体归属与统计](api-media-safety.md)。

指定会话 + 日期范围，只写你给的输出目录，**不碰 live 的 raw / processed / 归档**。

```powershell
python "$SkillRoot\scripts\export_on_demand.py" --session <wxid或显示名子串> --start 2026-05-01 --end 2026-05-31 --out <输出目录>

# 周期性追加到已有会话夹；省略 --start 时从目标夹最新分日 md 的日期起重导
python "$SkillRoot\scripts\export_on_demand.py" --session <wxid或显示名子串> --merge-into <已有会话夹> [--end 2026-05-31]
```

| 参数 | 说明 |
|---|---|
| `--session` | wxid，或名字子串：当前显示名（有备注即备注）与 `/contacts` 名册里的原名都参与匹配 |
| `--list-sessions <关键词>` | 列出匹配候选并退出，名字与备注不同时标出 `（原名：…）`，行尾注明命中的是 wxid / 备注 / 显示名 / 原名。**拿不准会话名时先用它** |
| `--start` / `--end` | 日期，`2026-05-01` 或 `20260501` 都接受。一次性 `--out` 模式省略哪一边就不限制哪一边，两者都省略即本机可读的全部历史；目录日期取实际消息边界，空结果缺省边界取当天。合并模式省略 `--start` 时仍取目标夹最新分日 md 的日期（边界日会重导），省略 `--end` 时取运行当天 |
| `--out` | 本次导出的输出根目录；与 `--merge-into` 互斥，一次性产物继续使用带日期范围的目录名 |
| `--merge-into` | 增量合并进已有会话目录；目标必须已存在，分日 md 与媒体并入该显式目录，`_raw/` 仍按日期范围累积 |
| `--merged` | 额外产出整段合并 markdown。合并模式会按目标夹全部分日 md 重建；若同名 merged md 已存在，即使未给此参数也会重建 |
| `--group-window` | 群聊启用上下文窗口筛选。**默认关 = 保留全量** |
| `--no-asr` | 关闭语音转写 |
| `--no-media-copy` | 不把媒体复制到 markdown 旁 |
| `--include-files` | 文件默认保存；显式指定时要求完整，缺失或扫描异常退出码 3。默认缺失退出码 0，逐条列在 `files/README.md` 和 `manifest.json`。保留消息原名与已有编号，同名异内容追加 `(n)` |
| `--no-files` | 本次关闭 canonical 文件 `source` 获取和原名 `files/` 输出，不读取附件来源；与 `--include-files` 互斥。已有归档链接仍受摄取保护 |
| `--files-root` | 本次附件源目录，相对 config 目录；不必同时写 `--include-files`，与 `--no-files` 互斥。归档 CAS 仍自动当来源；独立于 `--no-media-copy` |
| `--allow-excluded-session` | 仅本次旁路 `[daily_export].excluded_session_usernames`；没有此参数时显式点名排除会话会中文拒绝 |
| `--config` | 配置文件路径 |

前提同 §1（需要 API 服务）。

所有导出入口默认读取 `[file_attachments].enabled = true` 与有序 `sources = []`；空列表退回 `[favorites].account_dir/msg/file`，按需兼容旧 `[on_demand].files_root`，归档 CAS 自动参与。配置、只读与降级语义见 [文件附件](file-attachments.md)。

群聊名册与日常链路使用同一冷却重试口径；三次请求仍未取得非空名册时，按需导出继续使用同群既有 canonical 名字、contacts、wxid 退路，不因辅助名字丢掉消息。

**可选老图片补数**：配置 `[image_backfill].script`（空字符串关闭，相对路径锚 config 目录），用当前 Python 解释器调用本机脚本；脚本须接受 `--canonical-dir`、`--config`、`--apply` 和版本化 `--report-json`。公开入口不内置私人路径或补数算法。

补数在本次 staging 写完、CAS 发布和 processed 生成之前执行；只填空图片 source，`--merge-into` 同样接入，`--no-media-copy` 不影响 raw 补数，`media_localize=false` 时不调用。日常 / 批量 / 摄取不消费此配置。工具失败、不可读或报告不完整时恢复本次原 JSON，继续以 `[图片]` 导出；不能把“未检查”或“按现役规则未找到候选”说成字节永久缺失。

结果按图片消息计数，CAS 去重不减消息数。警告在脚本已配置且状态不是 unavailable 时给出使用最终 raw 会话路径和实际 config 的手工命令；未配置时只给配置指引，unavailable 时指出脚本缺失路径并引导修正 `[image_backfill].script`，不打印手工命令。手工补 raw 不会自动更新 processed / merged，离线重建可用 `process_existing_raw.py`，**先准备隔离 config 的 processed / archived 落点**，避免触及日常数据；合并文件仍需另行重建。doctor 只检查脚本是否存在，不运行补数或证明其可用。

## 4. 环境体检 `doctor.py`

只读诊断，不启动 WeFlow、不改文件。**排障先跑它，比读代码快。**

```powershell
python "$SkillRoot\scripts\doctor.py"
```

| 参数 | 说明 |
|---|---|
| `--config` | 配置文件路径 |
| `--json` | 输出结构化结果，供自动化消费 |

检查内容随后端而变：API 后端查 `/health`、token、对已知非空会话的消息语义探测（health 通 ≠ 数据可读）、语音 worker 就绪；legacy GUI 后端查可执行文件与 CDP。另外检查四个数据根。

## 5. 并入旧导出快照 `archive_exports.py`

把换机备份、`--out` 的一次性产物等旧目录摄取进长期归档库。**默认只复制、不动源树。**

```powershell
python "$SkillRoot/scripts/archive_exports.py" --raw-root <旧raw目录> --processed-root <旧processed目录>
```

| 参数 | 说明 |
|---|---|
| `--raw-root` | 要摄取的 raw 树，可重复；多个根作为同一批次预检 |
| `--processed-root` | 要摄取的 processed 树 |
| `--print-plan` | 只读输出一份 JSON 计划，不创建目录、备份、日志或状态；不可与 move / force 参数同给 |
| `--archive-raw-root` | 只读计划的显式归档 raw 根；不传时从 config 解析 |
| `--move-source` | 只删除已成功落盘且字节未变的源文件，再清空目录；schema / 区间审查失败时保源 |
| `--keep-source` | 旧命令兼容参数，现在是 no-op |
| `--force-overwrite` | 只放行「机器判不出新旧」的覆盖冲突；同身份旧件即使路径不同也受检，不能越过身份缺失、时间倒退、身份错配或目标阻断 |
| `--config` | 配置文件路径 |

写入前整批预检：判定 incoming 更旧就**拒绝整批、退出 `1`、一个文件都不写**（报告最多列 12 条），坏的 incoming JSON 逐个跳过并在结尾汇总。单日聊天按 `session.wxid` 与文件名日期解析到既有会话目录，重新写入的文件名统一为 `<目录名>_<yyyymmdd>.json`。批量摄取将替换或退休的每份旧聊天都须由 incoming 的消息身份多重集合覆盖，包含目标同名件；原件先保存到 archived 下的 `raw-folded/<批次-入口>/` 并复读，附 SHA256 与覆盖证明 manifest。覆盖失败、旧聊天正文不可读或 schema 非法、目录身份冲突、多个 incoming 同键或无法解析的聊天形态均为不可强放的硬阻断。仅支持一级会话目录内的单日聊天；不拆分多日 JSON，也不额外核对消息日期。媒体跟随解析后的会话目录，CAS 布局不变。

目标解析与执行共用 `wechat_diary_core/raw_archive.py` 的计划，身份与原覆盖护栏共用 `chat_identity.py`。先预览可用：

```powershell
python "$SkillRoot/scripts/archive_exports.py" --print-plan --archive-raw-root <归档raw根> --raw-root <暂存根一> --raw-root <暂存根二>
```

stdout 只有一份 JSON，含每个聊天的 target、旧文件 / 摘要 / 覆盖证明、非聊天配对与阻断原因；`retainedDirectories` 列出执行后预计仍有内容的旧目录、剩余文件和 media 等保留原因。合法计划即使含阻断也完整输出，硬阻断或 schema 失败退出 `1`；身份齐全但正文变化的 `forceEligible` 单列，不代表已授权覆盖。输入根非法时 stdout 为空、错误进 stderr。只读计划不支持 processed；计划与实际摄取都拒绝源根与 archived 根重叠。计划输出包含本地路径和会话信息，应保存在自己的数据工作区。

实际摄取只删除已经清空的旧目录，保留明细写入 archived 下的 `raw-fold-report.json`，同时按条目生成 `raw-fold-report.md`；日常 fallback 共用这份报告。报告 v2 的 `items` 带 `entrypoint`，会话问题按入口、wxid、日期累积，只更新本轮触达的键；确认该日恰好一份、成功发布且未走退路才清除，批量不会覆盖日常条目。新条目的 `details` 记录 incoming、最终目标的身份与消息数、保留源位置，`affectedIdentities` 记录受影响目标的身份键；无法读取的消息数为 null，不冒充零。md 提供通用 Agent 开场词，正文列出具体路径与不处理的持续影响；控制台指向 md，日常入口复用改名报告的 Notepad 打开函数，只在内容变化且有待处理项时打开。旧报告没有的字段标为未知；清空后 JSON 和已有 md 保留空态，不新建空 md、不弹窗。暂时无法读出身份的旧候选路径持续保留，不能视为问题已解决。改名合并将目录保留明细写入原合并报告。正常承接新文件的目标目录不算“旧目录保留”。

JSON 解析失败或条目结构不合法时（包括 detail 缺 incoming / legacyTarget、嵌套 identity 类型错误），先将整份原件封存为 `raw-fold-report.corrupt-<时间戳>.json`，警告指出路径，然后建立新账本继续记录。旧版可缺省的 details / 消息数仍兼容；存在的字段须满足其消费类型。报告中兼容旧格式的 `legacyTarget` 键记录本轮实际受保护的最终目标。报告读取、封存、更新或 Markdown 渲染异常只打印 `[WARN]`，不阻止已安全发布 raw 的清源及其余 processed 合并。

轮转隔离 daily 的 `ApplyResult.retained`，保留原源身份，并用 `isolated_sources` 记录成功搬移后的路径；本轮 processed 合并收到现存隔离副本，失败项仍指向 live。隔离根由 archived 派生为同级 `<archived名>-retained/<时间戳>/`，manifest 为同级 `<时间戳>.manifest.json`。apply 在任何归档写入前复用现有根关系谓词，隔离根与 archived 或任一源根重叠就拒绝本轮写入并告警；两处规划入口守卫不变。复制、复读校验后才删源，CAS 先复制、依赖它的 JSON 先删源。归档侧 `retainedDirectories` 的旧目录残留不搬。隔离批次删除或摄取移空后，下一次轮转按子目录是否存在清项；孤儿 manifest 只提示。

apply 开始时从 live 字节收集本轮引用依赖，引用 CAS 延迟删源；区间在 apply 期进入保留时，其现存 CAS 也纳入本轮保留集。隔离从归档补取 CAS 时校验名称 md5 与原输入指纹；不符合则保留该源并报告。输入本来悬空的引用不补造，计划判定不变。依赖信息仅存在本次 `ApplyResult`，不落跨轮 processed 状态。编码／值错误按单文件处理，报告 JSON 可无损转义特殊路径；apply 新原因进入 json/md，仍有非空隔离批次时不报告“raw 已无待处理项”。

渲染器与发现函数没有输入排除集，live raw 中有什么就处理什么。`clear_first=True` 正常清空输出目录。`archiving.chat_render_targets`、`archiving.chat_sidecar_targets`、`preprocessing.moments.moments_render_targets` 分别给出会话、sidecar、朋友圈的相对目标路径，渲染写入与本轮合并判定共用这些函数。合并端从本次 config 读取用户名及目标子根，与 runner 共用本人朋友圈 subroot 常量和目标子根规范化函数，不按日期粗略扣住其它类型的输出。

`workspace.plan_processed_merge` 只用显式传入的本轮 `retained_sources` 计算处置：未触及的文件正常并入；触及的 1:1 会话日文件跳过；触及的多对一日文件在归档已有同路径时跳过，没有同路径时并入并报告。没有本轮保留源时没有跳过项，不读取历史账本或 processed 记录。跳过文件留在 live，不受输出保护，下次 `clear_first` 清掉。归档 processed 属于历史快照；需要同步归档 raw 时手工按日重生。

`archive_existing_processed` 整树并入已有 processed，保留可选 config 参数作为调用兼容，不读取账本或推导保留集。批量 `archive_exports.py --processed-root` 先检查全部 raw／processed 候选的碰撞，任何拒绝均在首次写入前返回。通过后，processed 整批复制或移动；默认复制模式的 raw 副本不参与 processed 判定。`--force-overwrite` 仍只放行现有规则允许人工确认的碰撞。归档 processed 不自动按 raw 重建；单目录补渲染会以单会话覆盖整日多对一文件，按日全集工具就绪前不要这样操作。

`processed_reporting` 只维护报告 Markdown 的「processed 影响」段，不增加或改写 raw 账本字段。该段分别列出被跳过的 1:1、多对一文件，以及归档无同路径而并入的文件；现存 Markdown 没有生成时点记录，无法确认含／缺某输入贡献时会如实标注。未解决记录在后续报告刷新中保留，重复相同报告不重新弹窗；报告异常只 WARN，不阻断已安全执行的合并。处理完 raw 后，这些输出由未来的「processed 按日重生」入口接管。**入口就绪前不要用 `process_existing_raw` 单目录补 sidecar／朋友圈日文件，它会以单会话覆盖整日。** `--day` 不筛输入，不能使单目录重处理成为按日全集重生。账本只记保留路径；不要把新导出写回同一保留路径并期待自动解除排除。

日常轮转对计划的最终 target 与 retire 统一终检，不根据 action 的种类或来路豁免。覆盖失败仍可采用原按名退路，但退路的最终目标也必须通过终检。同字节 no-op；合法聊天替换要求同 wxid、同日且覆盖全部消息，日常可不备份；异身份、未知身份、未覆盖或非法 incoming 遇到现存聊天时保留源并报告。同身份同日的坏旧正文只在日常允许先备份复读再修复，manifest 明记 `backupBasis=archive_unreadable`。退休旧聊天必须有覆盖证明与可复读备份；逐字节相等时可用 `identical_sha256` 证明，不冒充代际身份比较。非聊天异字节走碰撞规则，CAS 冲突不可强放。被保留输入只保留可识别的实际 CAS 引用；截断前缀只用于识别媒体依赖，不能作为合法聊天或覆盖证明。目标不存在且无需保源的日常 CAS / legacy `media/` 优先同卷移动。执行前再次校验源、目标和旧件摘要，并拒绝终检后修改的目标、退休列表或备份义务。

根级本人朋友圈区间 JSON 使用 §8 的动态与媒体覆盖判据。归档计划先确定实际发布路径（含必要的 `_保留_<唯一标识>`）与全部退休兄弟；同输入的保留路径稳定。同批顺序与原 publisher 一致：后项看到的是磁盘现状加前项计划发布、减前项计划退休；媒体判断看到整批计划落盘的附件。执行只使用计划，不重选目标或重枚举兄弟：媒体先落盘、旧件先备份复读、新 JSON 发布成功后再移出退休旧件。本批产生的旧件也遵守备份要求；同路径不同字节版本分别存储，manifest 的 `backupPath` 指向该版备份（旧 manifest 无此字段时使用 `path`）。备份分配避开账本、已有不同字节备份及被普通文件占用的目录前缀；写完账本后再核本项备份 SHA，才发布新 raw。同名但无法覆盖时保留新旧两份，`--force-overwrite` 不能跳过覆盖判据；既有整批预检仍拒绝多个同目标异字节 incoming 与同路径 CAS 字节冲突。退出 `3` 表示本批发布过程中出现旧区间待审查或移出失败；此时 `--move-source` 保留整批 raw 源树。

单日朋友圈碰撞复用 `compare_coverage`：两份具有 `posts` 与 `filters` 的导出，文件名 digest 相同时才进入证明，实际账号集合仍须一致。digest 识别同时支持 `朋友圈导出_<YYYYMMDD>_<digest>`、区间名称及其既有保留后缀；`range_digest` 与区间发布范围不扩大。覆盖通过的单日 JSON 原字节替换且不备份；未覆盖则拒绝替换，保留 `coverage.reasons` 中的具体动态身份或媒体引用。日常入口按隔离规则保留 incoming，批量不能用 force 越过覆盖失败。其余非聊天文件的碰撞与备份规则不变。

范围 action 需要本批前序对象时，计划额外列出 `projectedObjects`（归档逻辑路径、`producedBySource`、SHA；空生产者表示原本为空或先前计划退休后的空位）与 `orderedAfterSources`。`targetBeforeSha256` 仍表示计划开始时的磁盘目标；`rangeInitialFiles` 绑定根级文件命名空间，包含不符合区间正则但可能被 Windows 同路径解析命中的大小写别名。终检用已验证的源字节检查将来的对象，执行前再检查初始文件 / 媒体证据，执行到该 action 时核对现场 SHA。执行顺序、对象证据和依赖也被封存；后追加拒绝会保留依赖它的后项，不能跳过前序动作后继续使用其虚拟结果。执行中若前项失败使现场偏离计划，后项停止，不在写入阶段重新规划。

## 6. 打开产物 `Open-LatestInsights.ps1` / `Open-InsightsByDate.ps1`

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "$SkillRoot\scripts\Open-LatestInsights.ps1" -Workspace "$Workspace"
```

`Open-LatestInsights.ps1` 参数：

| 参数 | 说明 |
|---|---|
| `-Workspace` | 工作区路径；insights 根从其 `config.toml` 的 `[paths].insights` 解析 |
| `-NoOpen` | 只打印「解析到的根 + 命中文件」，不启动编辑器。**排障与自动化验收入口** |
| `-NoPause` | 结尾不等回车 |

`Open-InsightsByDate.ps1` **参数并不相同**，多两个：

| 参数 | 说明 |
|---|---|
| `-Date` | 要打开的日期 |
| `-InsightsRoot` | 直接指定 insights 根，**绕过 config 解析**（config 不可用或想临时指向别处时用） |
| `-Workspace` / `-NoOpen` / `-NoPause` | 同上 |

## 7. 初始化 Git worktree 配置 `init_worktree_config.py`

在**目标 worktree 根目录**运行。脚本自动从当前 Git worktree 发现主工作区，并生成本 worktree 的 gitignored `config.toml`：代码继续取当前 worktree，四个数据根与可选本地 voice fallback 路径则全部指向主工作区。不要在这之后顺手跑完整导出；完整导出会轮转主工作区的真实数据。

```powershell
python "$SkillRoot\scripts\init_worktree_config.py"
```

| 参数 | 说明 |
|---|---|
| `--main-root` | 主工作区根目录。自动发现失败或需要指定其他主工作区时才传 |
| `--force` | 已有本 worktree 的 `config.toml` 时覆盖它 |

## 8. 批量 canonical raw 导出 `export_bulk_raw.py`

导出全部会话或一组指定会话的任意日期范围；只写显式输出根，不碰 live raw / processed / 归档，且不产 processed。先以 `media=false` 建可续跑的逐日消息数 plan，再按本地日历日组成目标大小的块带媒体导出；一个活跃会话日一个 canonical JSON，空日不造空文件。

```powershell
# 不写日期时使用 config.toml 的 [bulk_export]；空 end 每次滚动到昨天
python "$SkillRoot\scripts\export_bulk_raw.py" --out <raw输出根>

# 开跑前完全离线查看本次实际区间；stdout 只有一行 JSON
python "$SkillRoot\scripts\export_bulk_raw.py" --print-range --out <raw输出根>

# 全部会话；显式 CLI 日期走独立的 plan 冻结守卫
python "$SkillRoot\scripts\export_bulk_raw.py" --start 2026-07-02 --end 2026-08-05 --out <raw输出根>

# 续跑既有 plan：空 end 会补到昨天，已覆盖历史不重规划
python "$SkillRoot\scripts\export_bulk_raw.py" --out <同一个raw输出根>

# 指定一组会话；--session 可重复，接受 wxid 或唯一的显示名子串
python "$SkillRoot\scripts\export_bulk_raw.py" --start 2026-07-02 --end 2026-08-05 --out <raw输出根> --session <会话一> --session <会话二>
```

| 参数 | 说明 |
|---|---|
| `--start` / `--end` | 必须同时给或同时省略。显式给出时配置完全不参与；与 plan 不一致默认拒绝，只有配合 `--expand-range` 才能扩大。格式 `yyyy-mm-dd` 或 `yyyymmdd`，首尾都包含 |
| `--out` | 必填的 canonical raw 输出根；不会从 `[paths].raw` 猜落点 |
| `--self-moments` | 独立的本人朋友圈模式，只读取 `[daily_export].self_moments_usernames`；默认走累积模式；不进入聊天导出，不读写聊天 plan/state/对账 |
| `--moments-user` | 可重复；指定账号（wxid）的朋友圈独立模式，规则同 `--self-moments`，二者只能选一个。重复值自动去重 |
| `--snapshot` | 朋友圈改走区间快照模式（2026-12-20 之前的默认），只能搭配 `--self-moments` 或 `--moments-user`；见下文「朋友圈区间快照模式」 |
| `--accumulate` | 朋友圈累积模式，现已是默认，写不写都一样，保留以兼容旧命令；不能和 `--snapshot` 同给 |
| `--skip-comment-images` | 本次不调用 `[moments_comment_images].script`；以前补上的评论配图照样保留 |
| `--session` | 可重复；wxid 或唯一显示名子串。省略即全部会话 |
| `--force` | 忽略已完成区间并重导；mapper 改进后刷新历史产物时使用 |
| `--chunk-target` | 每个导出块的目标消息数，默认 `10000`；单日超标时该日仍独立成块 |
| `--replan` | 强制以 `media=false` 重算本次范围的逐日消息数；只刷新 plan，不会重导已完成块 |
| `--expand-range` | 仅用于显式 CLI 日期：允许扩大既有 plan 区间；只能扩、不能缩。配置路径的扩区间不要求此开关 |
| `--retry-no-local-records` | 重新尝试已判定为「本机无记录」的会话；默认不再向这些会话发消息 API 请求 |
| `--log` | 把 driver 自身 stdout/stderr 逐行加 `[HH:mm:ss]` 后追加写入 UTF-8、LF 日志；控制台原文不变。与 `--print-range` 同给时忽略且不创建日志 |
| `--print-range` | 完全离线解析实际区间后退出；不构造 backend、不读会话名册、不写任何文件。成功时 stdout 恰好一行 JSON，含 `start`、`end`、`source`、`planRange`、`expands`；失败时 stdout 为空、中文错误走 stderr |
| `--config` | 配置文件路径 |

CLI 省略日期时，每次都读取 `[bulk_export]`：键缺省或空 `start` = `2010-01-01`，键缺省或空 `end` = 昨天；两者也可写具体日期。无 plan 时直接用配置创建首个区间；有 plan 时先拒绝显式固定边界造成的收缩，再以 `min(plan start, config start)` / `max(plan end, config end)` 钳位，所以区间只会不变或扩大。空 `end` 会滚动补到昨天；如果 plan 已到昨天或未来则静默沿用。想让区间冻结不再前移，就给 `[bulk_export].end` 写一个显式日期。任何实际扩大都会打印旧区间、新区间和需补规划的会话数。

逐日 plan 写在输出根同级的 `.<输出目录名>.bulk-export-plan.json`，状态写 `.<输出目录名>.bulk-export-state.json`（运行中有同名 `.journal` 追加账本），均不混进 canonical raw。plan/state/reconciliation 只存非零日消息数，另以完成区间证明其余天确实规划或导出为 0；覆盖缺一天时不会给出假分母。旧 v1 plan/state 会无损读取并在本轮压成 v2，不要求 `--replan`。

日常 `.export-state.json` 已判定的「本机无记录」会话会导入 plan 的 `noLocalRecords` 第三态；批量规划中新命中同一套四道证据判据的会话也进入该段。后续默认零请求、只在汇总显示数量；显式 `--retry-no-local-records` 才重新尝试。真失败仍逐轮重试、按错误指纹分组打印显示名；名字与 canonical 目录同样优先取 contacts 当前名，缺失才退 wxid。每完成一个块立即记账；若 canonical JSON 或它引用的媒体文件被删除，该块会自动失效并重导。每轮还会写 `.<输出目录名>.bulk-export-reconciliation.json`，逐会话列出稀疏的 plan/实际计数、覆盖区间与差异；控制台同时显示差异日与覆盖缺口。两遍之间的新消息会被报告为漂移，不作为导出失败。

退出码：`0` = 真失败为 0 且本次实际区间覆盖完整；已完成状态和「本机无记录」不算失败。`1` = 至少一个真失败、群名册坏状态守卫要求停止，或 reconciliation 的 `incompleteCoverageDays > 0`；`2` = 工作区或会话选择错误。汇总把「失败 N；本机无记录 M」分开打印。群成员名册三次请求仍失败时，当前消息块继续按同群既有 canonical 名字/contacts/wxid 退路落盘；若最近 5 个有消息群中至少 4 个名册重试耗尽，程序会先写紧凑 state、对账和汇总，再以退出码 `1` 停止，提示重启 WeFlow API 服务并用原命令续跑。平台型会话是否跳过仍服从 `[daily_export].skip_official_accounts`。若两个不同 wxid 经名称净化后会写进同一个 canonical 目录，程序会在第一条消息请求前拒绝整批，避免后写会话静默覆盖先写会话。

**朋友圈模式（`--self-moments` / `--moments-user`）**：上述聊天 plan 冻结、续跑与对账规则都不参与。不能搭配 `--session`、`--force`、`--chunk-target`、`--replan`、`--expand-range`、`--retry-no-local-records`。显式成对日期优先，不读取既有聊天 plan。控制台总会打印实际生效区间；组合 `--print-range` 仍完全离线，`planRange=null`、`expands=false`，不创建日志。默认走下文的「朋友圈累积模式」；加 `--snapshot` 走「朋友圈区间快照模式」。

**朋友圈区间快照模式**（`--snapshot`）：省略日期时直接用 `[bulk_export]`，缺省 `2010-01-01` 到昨天。

```powershell
# 本人朋友圈，区间快照
python "$SkillRoot\scripts\export_bulk_raw.py" --self-moments --snapshot --out <raw输出根> --config <config.toml>
# 冻结一个区间，补刷缓存后原样重跑
python "$SkillRoot\scripts\export_bulk_raw.py" --self-moments --snapshot --start 2010-01-01 --end 2026-10-05 --out <raw输出根> --config <config.toml>
```

一轮产出一份根级 `朋友圈导出_区间_<YYYYMMDD>-<YYYYMMDD>_<digest>.json`，两个日期取最终 canonical 动态的**实际最早、最晚本地日期**，不取请求边界；即使起止同一天也不会撞日常 `朋友圈导出_<YYYYMMDD>_<digest>.json`。零动态发布 `朋友圈导出_区间_空_<digest>.json`；空结果不能覆盖含动态的旧文件。正文、点赞、评论保留现役 canonical 结构；媒体先发布到 `_media` CAS，JSON 最后发布。结尾显示动态总数、按年份计数、本地时区最早/最晚时间、媒体发布引用数（含 Live Photo，复用 CAS 也计数）、未解密/缺失媒体的动态数（一条动态多份媒体缺失只计一次）。

新 JSON 发布成功后，自动检查同 digest 的旧区间（包括首版请求日期命名的区间及保留文件）；还要求实际账号集合一致。**完全覆盖** = 每个旧 post 的账号与 id 在新文件中存在，且旧 post 的每个已落地媒体引用（含 Live Photo）在新文件同一 post 中有同类、可读且逐字节一致的媒体，旧评论的配图还须挂在新文件的**同一条评论**上；CAS 文件名 md5 还须与内容一致。只检查 URL、不含本地路径的媒体不构成删除约束；旧本地媒体不可读、空或重复 post 身份、坏 JSON 等无法核验的情况保留旧文件并打印原因。评论、点赞、昵称和 `exportTime` 允许改变，报告对应变化计数（前三者按旧 post 计数，`exportTime` 按文件计数）。日常单日文件、其他 digest 和 CAS 对象不删除。

若新旧常规文件名相同但覆盖不满足，旧文件原名原字节保留，新文件加 `_保留_<32位唯一标识>` 后缀；后续覆盖满足时仍可收敛这些保留文件。覆盖判据唯一实现在 `wechat_diary_core/moments_ranges.py`，导出与归档计划共用。导出根继续由 `publish_range` 发布；归档摄取由 `raw_archive` 执行已终检的计划，并为退休旧件增加可复读备份。发布失败不删除旧文件，旧文件移出失败不撤回新文件。

`/sns/export` 走独立数据面 `[export_backend.weflow_api].moments_request_timeout_sec`（新键缺省即生效，默认 `3600` 秒）；探活/列表仍用 `request_timeout_sec`，消息仍用 `message_request_timeout_sec`。超时提示调整朋友圈键并原命令重跑。此模式退出码：`0` = canonical 已发布且无旧区间待审查（含空结果或缺媒体降级，缺失计数与 WARN 可见）；`1` = 配置、请求、映射或发布失败；`2` = 工作区解析或 CLI 用法错误；`3` = 新文件已发布，但有旧区间未覆盖或删除失败，需要查看报告。`0` 不证明服务端历史全齐：动态来自本地 SNS 缓存，已有动态的媒体下载可能访问 CDN；更早动态需先在 PC 微信本人朋友圈向下浏览，再原命令重跑。没有自动拉取未缓存动态的 HTTP API。

**朋友圈累积模式**（默认，2026-12-20 起）：`--self-moments` 或 `--moments-user <wxid>` 不加 `--snapshot` 就走这里。每次都全量拉一遍，写入时只新增文件。旧 JSON 和 CAS 一个都不改、不删。拉取和映射与区间模式相同，不同在写入：

- 每次拉取最多新增一份 `朋友圈导出_累积_<本地拉取时刻 YYYYMMDD-HHMMSS>_<digest>.json`，同一秒撞名时加 `_2`、`_3`。它是合法的 canonical 朋友圈 JSON，另有一个 `accumulate` 块：`pulledAt`、`requestedRange`，以及 `seen`（本次看到的每条动态的 `[username, id, 版本指纹]`）。`posts` 只放输出根里**还没有的版本**，逐条原样。版本指纹覆盖整条动态，只排除媒体、实况、评论表情里的 CDN 链接字段（键名以 `url` 结尾或等于 `thumb`）。所以评论增删、点赞、昵称、正文、媒体 md5 任何一处变了，都会存成新版本。
- 「库里已有」只认 `--out` 根级、实际账号集合相同的**累积文件**里真实存在的 `posts`。区间和单日快照不算：它们以后可能被同名覆写或退役，回执不能靠它们存版本。所以在已有快照的目录里第一次累积时，会把本次全部版本存一遍，控制台报「首次存进累积库」的个数。不过「新动态」「历史新增」「本次未见」这几项统计仍参考全部快照。手工删掉旧累积文件后，下次拉取会把缺的版本重新写回来。
- 没有新版本、`seen` 与最近一份累积文件相同、且「本次未见」的判定也没变时，不写文件，打印「无变化」。日期范围扩大、把一条已经不见的旧动态新纳入范围时，判定变了，就会写一份回执。默认终点每天顺延一天，不会因此天天写。拉到 0 条时一律不写：库里在本次区间内有动态，退出码 `3`（多半是本机缓存或账号问题）；库里也没有，退出码 `0`，并提示核对 wxid。
- 控制台汇总回答「有没有新增」：新动态多少条，其中「历史新增」多少条（早于库里最晚的一条，多是新开放可见或本机新加载的旧动态）；已有动态的新版本多少条；本次未见多少条（库里照旧保留）。
- 缺省区间起点为 `[bulk_export].start`（缺省 `2010-01-01`）；终点在 `[bulk_export].end` 显式写了日期时用它，否则为**今天**。显式 `--start`/`--end` 优先，`--print-range` 输出同一结果。
- 退出码：`0` = 写入或无变化；`3` = 零动态保护触发，**未写文件**（区间模式的 `3` 是已发布但有旧区间待审，含义不同）；`1`/`2` 同上。
- 输出根里有同 digest、同账号集合的累积文件时，区间发布进入只增状态：导出根的 `publish_range` 和归档摄取都**不退役任何旧区间**；同名且字节不同的区间一律加 `_保留_` 后缀另存，不覆写。归档摄取把同批带进来的累积文件也算在内。累积文件本身进归档时按普通文件搬运，不进区间退役。

```powershell
# 累积拉取某人的朋友圈（默认模式）；重跑只追加，不删不改
python "$SkillRoot\scripts\export_bulk_raw.py" --moments-user <wxid> --out <raw输出根> --config <config.toml>
```

渲染端（`per_post`）合并同一条动态的所有版本，规则见 [朋友圈格式](processed-format.md#4-朋友圈自己与目标-sidecar)。日常链路的目标朋友圈仍是单日拉取，不走累积模式。

**朋友圈评论配图**：WeFlow 导出不含评论里的图。配置 `[moments_comment_images].script`（空字符串关闭，相对路径锚 config 目录）后，每日朋友圈与本节两种朋友圈模式都在写 JSON 之前补图；`--skip-comment-images` 只跳过本次。公开仓不分发取图方法，脚本须守下面的协议（版本 1），用当前 Python 解释器调用：

`<script> --request <请求.json> --out-dir <目录> --report-json <报告.json> [--config <config.toml>]`

- 请求：`{"schema_version": 1, "posts": [{"username", "id"}]}`，列出本次有评论的全部动态。已经带图的也会再问：靠它发现还缺的图，也靠它纠正以前挂错的。
- 报告：`{"schema_version": 1, "status": "completed", "posts": [{"username", "id", "found", "comments": [{"nickname", "refNickname", "by_author", "content", "images": [{"file"}], "download_failed", "decrypt_failed"}]}]}`。每条请求的动态都要答复，本机没有的写 `found: false`；`comments` 按原顺序列全部评论（不含点赞），没图的 `images` 为空。`refNickname` 是回复谁，不是回复就写空字符串；`by_author` 是评论者是否动态作者本人，按账号判断。`file` 相对 `--out-dir`，指到目录外的不收。失败时退出码非 0，可在报告里写 `reason`。
- 脚本的临时文件一律放 `--out-dir` 里：超时（`120 + 30 × 动态数` 秒）会被强制结束，由调用方删整个目录。

补图规则：

- **认评论**：同一个人、对同一个人、说同一句话，才算同一条；作者改过名不影响。这样的评论有好几条时，两边条数相等按先后对应，条数不等就不猜，计入「分不清是哪条评论」。图片须能完整解码，存进 `_media/images/`，写成该评论的 `images[]`。
- **旧图不丢**：先从已有导出里把同一条评论的图接过来（单日看 raw 根与归档 raw 根的同名文件，区间与累积看 `--out` 根同账号的导出），再取图。脚本失败、跳过或没配，都不会让已有的图离开它的评论，累积库也不会因此多出没图的版本。这次完整取到、又和旧图不同的，以这次为准，控制台会写明换了几条。后来才补上的图，会让那条动态多一个新版本。
- **单日同名重跑**：旧文件里有图的评论在新文件里没了，旧文件原样保留，新文件加 `_保留_` 后缀。
- **缺口**：动态未找到、下载失败、解密失败、文件无效、对不上评论、分不清是哪条评论，逐类计数并打印动态时间。整步失败或有缺口都只 WARN，导出照常：日常入口按「with warnings」以 `1` 结束，批量入口的退出码不变。

## 9. 离线群成员名字回填 `backfill_group_names.py`

扫描一个 canonical raw 根，用同一 `session.wxid` 下已经解析出的成员名字，回填仍显示为裸 wxid 的群消息。纯离线，不调用 WeFlow、不重取消息或媒体，也不生成状态文件。

```powershell
# 先预览，不写文件
python "$SkillRoot\scripts\backfill_group_names.py" --raw-root <canonical raw根>

# 确认计数后实际写入
python "$SkillRoot\scripts\backfill_group_names.py" --raw-root <canonical raw根> --apply
```

| 参数 | 说明 |
|---|---|
| `--raw-root` | 必填；要扫描和回填的 canonical raw 根 |
| `--apply` | 实际写入；省略时只打印可修复文件、消息、字段和仍无证据的数量 |

受影响集合由产物自描述：`senderDisplayName == senderUsername`，引用发送者对应 `quotedSenderDisplayName == quotedSender`。名字证据严格按 `session.wxid` 隔离，不信目录名前缀；只有命中该集合才会更新显示名，并仅在昵称/备注为空或仍等于 wxid 时补值。已有非 wxid 名字一律不覆盖。写入只替换单条消息里的 `senderDisplayName`、`senderNickname`、`senderRemark`、`quotedSenderDisplayName` 字符串；若文件不是现役 canonical 序列化形状，脚本会拒绝整文件重写。

该入口只修 raw。已经生成的 processed、Diary 和 insights 不会回溯更新；后续蒸馏读取修复后的归档 raw 才会受益。名字曾由旧 canonical 退路解析成功、但实际已经过期的部分降级，因字段不再等于 wxid 而无法从产物识别，本工具不会覆盖。

## 10. 暂存态群名字重算 `repair_group_names.py`

用于尚未摄取的批量 canonical raw：先把唯一的降级判据固化成外部证据，再重取现时群名册，离线统一重算名字事实与派生缓存。**不得跳步或交换顺序**；`backfill_group_names.py` 会抹掉部分待修判据，所以只能排在名册重算之后。

`--evidence-dir` 必须是调用方指定的工作区侧目录，且与 `--raw-root` 分离；工具会拒绝代码仓内目录。清单、名册快照、索引和报告都含群标识或成员信息，不得提交。所有子命令默认 dry-run；`--apply` 的含义按阶段分别是“落外部证据 / 写 raw / 落复扫报告”。

| 参数 | 说明 |
|---|---|
| `--raw-root` | 三个子命令都必填；只扫描或修改这个 canonical raw 根 |
| `--evidence-dir` | 三个子命令都必填；工作区侧证据目录，必须与 raw 根和公开代码仓分离 |
| `--config` | 仅 `prepare` 使用；`--apply` 时据此连接 WeFlow API |
| `--apply` | `prepare` 落清单并调 API；`recompute` 写 raw；`rescan` 只落报告 |

```powershell
# ① 只预览降级清单计数，不写文件、不调 API
python "$SkillRoot\scripts\repair_group_names.py" prepare --raw-root <暂存raw根> --evidence-dir <新证据目录>

# ①+② 先落降级清单，再逐群重取名册并保存原始成员数组
python "$SkillRoot\scripts\repair_group_names.py" prepare --raw-root <暂存raw根> --evidence-dir <新证据目录> --config <config.toml> --apply

# ③ 先预览；确认后才按名册覆盖事实字段并重算显示名
python "$SkillRoot\scripts\repair_group_names.py" recompute --raw-root <暂存raw根> --evidence-dir <同一证据目录>
python "$SkillRoot\scripts\repair_group_names.py" recompute --raw-root <暂存raw根> --evidence-dir <同一证据目录> --apply

# ④ 仅在③之后，用既有“只填空”工具收残余
python "$SkillRoot\scripts\backfill_group_names.py" --raw-root <暂存raw根>
python "$SkillRoot\scripts\backfill_group_names.py" --raw-root <暂存raw根> --apply

# ⑤ 复扫每群残量；--apply 只把报告落进证据目录，不再修改 raw
python "$SkillRoot\scripts\repair_group_names.py" rescan --raw-root <暂存raw根> --evidence-dir <同一证据目录> --apply
```

`prepare --apply` 在第一条名册请求前确认 `degraded-name-snapshot.json` 已存在；同一证据目录已有本工具产物时拒绝覆盖，避免重算后反向刷新原始证据。全部 `@chatroom` 会话逐一处理，任意两次 `/group-members` 调用之间主动冷却至少 20 秒，每群最多 3 次；空名册与重试耗尽都记入 `group-roster-index.json` 后跳过，不阻断其他群。

`recompute --apply` 同时要求完整清单与完整名册索引，并校验 raw 文件集合、`session.wxid`、清单前摘要和名册快照摘要。名册命中的发送者会覆盖 `senderRemark`、`senderNickname`、`senderGroupNickname` 三个事实字段（旧产物缺群昵称键时补键），`senderDisplayName` 按 `remark > groupNickname > nickname > 既有兜底 > wxid` 重算；`quotedSenderDisplayName` 仍只填 `quotedSenderDisplayName == quotedSender` 的降级项。名册没有的成员完全不碰。写入沿用 canonical 消息片段替换与“允许字段之外不得变化”守卫，保留消息、媒体引用、顺序、`senderUsername`、换行风格和文件尾形状；完整成功后可原命令重跑，第二遍应为零改动。

## 11. 历史 appmsg 内容回填 `refill_appmsg_content.py`

输入任意 canonical raw 根，包括归档 raw、批量或暂存根。只处理 `weflow.source == http_api`、`type == 其他消息` 且 content 恰为可恢复卡片或位置裸标签的消息；不处理文本、引用、名片、群公告、媒体或已有正文。未知 appmsg 共用的 `[其他消息]` 也纳入重取，但必须经 API 类型核对。候选不等于已证实丢内容：样板文案过滤后仍可能合理地保持裸标签。

```powershell
# 完全离线统计规模；不读取配置、不调用 API、不写任何文件
python "$SkillRoot\scripts\refill_appmsg_content.py" --raw-root <canonical raw根> --scan-only
# 预览：会连接 WeFlow API，只按候选所在会话和日期请求，不取媒体
python "$SkillRoot\scripts\refill_appmsg_content.py" --raw-root <canonical raw根> --config <config.toml>
# 写入：逐文件保存改前原件，才原子替换
python "$SkillRoot\scripts\refill_appmsg_content.py" --raw-root <canonical raw根> --config <config.toml> --apply --backup-dir <新回退目录>
```

| 参数 | 说明 |
|---|---|
| `--raw-root` | 必填；递归扫描的 canonical raw 根，不从配置猜数据目标 |
| `--config` | API 连接与 `appmsg_text_max_chars` 的工作区配置；按共同规则发现；scan-only 不读取它 |
| `--scan-only` | 完全离线，只统计候选；不能同时 apply |
| `--apply` | 实际写入；省略时只重取和验证，不创建备份或改 raw |
| `--backup-dir` | apply 必填；必须与 raw 根互不包含，并在公开代码根之外；按 raw 相对路径保存原件，已有不同字节的备份拒绝覆盖 |

请求粒度为每个候选文件中的会话日，跨日区间文件仅请求有候选的日子，分页沿用现役 client。内存仅持有当前文件与当前日消息，不累计全部归档或 API 响应；同一会话日在多个快照中重复出现时会分别重取。`api_requests` 计 fetch 调用次数，分页的底层 HTTP 次数可能更多。不请求会话/联系人/群名册，不调用 ASR、OCR、图片视觉或媒体下载。API 内容渲染使用现役 mapper 的纯内容函数，不运行完整导出或媒体本地化。

身份须唯一匹配 `(localId, createTime)`；旧文件有 `platformMessageId` 时还须等于 API `serverId`，再核发送者、发送方向、canonical 类型与对应裸标签；不会只凭 serverId 匹配。重复身份、日期口径不一致或身份字段错位拒绝整文件写入；找不到消息或该日 API 失败只隔离相应消息。媒体模式不影响身份字段。发送者为空且无法按旧 mapper 的会话退路证明一致时保留原样。

身份核对与可修复范围分开：上述核对全部通过，但 API `localType` 的 base 不在 48/49（如 66、11000 的 `[其他消息]`）时，原样保留并计入 `still_bare`，不调用内容渲染、不触发整文件拒写；同文件可修的 appmsg 继续回填。范围外类型的 serverId、收发方向、发送者、canonical 类型或占位真不符时，仍按身份失败拒写整文件。`still_bare` 因而包含样板过滤、缺元数据及修复范围外等不可回填项，不等于 API 丢失消息。

写前两道检查：将指定 content 还原后的 JSON 必须等于改前对象；屏蔽这些 JSON 字符串 token 后，前后 UTF-8 字节必须完全一致。故其他消息的 content、source、转写、图片路径、元数据、键序、缩进、换行、BOM、尾空白均保留；重复 JSON 键无法证明安全，拒绝。重取后仍裸不算回填，不写文件。写前复读原文件检查并发变化，先确认备份字节一致，再用同目录临时文件与替换发布；运行时应避免其他工具并发写相同 raw，复读与替换之间没有跨进程锁。

stdout 为 JSON 行：逐文件只列相对路径、状态计数；末行汇总按原裸标签分组的 `candidate / refillable / refilled / missing / still_bare / rejected / api_failed`、涉及会话与会话日数。不输出消息正文或 API 错误响应；可用 PowerShell `Tee-Object` 存到工作区侧报告，报告路径本身可能含会话名，勿公开。dry-run 的 refillable 表示已通过写前检查，refilled 仅统计实际写入。scan-only 不检查 API 可恢复性。坏 JSON 另列相对路径与通用错误码。

退出码：`0` = 本模式完成且无异常/剩余（scan-only 的候选、dry-run 的可回填项不算异常）；`1` = 文件不可读、身份/字节/备份校验拒绝或 API 失败，可能已有其他文件成功写入；`2` = 配置、路径或参数导致启动失败；`3` = 无真失败，但存在 API 已无消息或重取后仍裸（含身份成立但 base 不在 48/49 的范围外类型），保持原样待审查。优先级为 2（启动）→1→3→0。中断后原命令续跑，已回填项不再命中；候选全部可恢复的根第二遍候选为零、零请求、零写入。missing/still_bare/rejected 未被修改，仍会被重试；不创建状态文件把它们伪装成已完成。

恢复：停止其他写入程序，把回退目录每个文件复制回 raw 下相同相对路径；只还原备份中存在的文件。PowerShell 示例（`$RawRoot`、`$BackupRoot` 使用本次参数）：

```powershell
Get-ChildItem -LiteralPath $BackupRoot -Recurse -File | ForEach-Object {
    $relative = [IO.Path]::GetRelativePath($BackupRoot, $_.FullName)
    $target = Join-Path $RawRoot $relative
    New-Item -ItemType Directory -Force (Split-Path -Parent $target) | Out-Null
    Copy-Item -LiteralPath $_.FullName -Destination $target -Force
}
```

**processed 采用分离重建**：本工具不写 processed 或既有 insights。processed 由 `archiving.archive()` 调用 preprocessing 后按会话日渲染，日常轮转再合并到 archived/processed；Diary、总结与 sidecar 消费它。群聊筛选、压缩、OCR 和历史渲染差异意味着无法保证整份重新渲染只改候选行。需要刷新时，仅对报告中的已改 raw 文件在新的输出根调用 `preprocess_export(..., image_mode="preserve_paths")`，配置显式关闭 `image_vision.enabled`，再调用 `archive([export], output_root=<独立目录>, clear_first=False)`；保留 paths 引用，不运行语音 fallback、日常或摄取入口。先审查隔离输出，再逐个决定怎样替换已有 processed；图片 OCR 文本可能与 preserve_paths 不同，禁止直接整树覆盖旧归档。raw 的回填不自动更新已经生成的日记。

契约回归：`tests/test_refill_appmsg_content.py` 覆盖上述写前守卫、API 隔离、字节保真、备份与幂等；入口路由由 `tests/test_skill_layout.py` 覆盖。

## 12. 朋友圈评论配图回填 `backfill_moments_comment_images.py`

给已经写好的朋友圈 JSON 补评论配图：以前没配取图脚本时导出的，或当时没取到的。以后的拉取由 §8「朋友圈评论配图」自动补，不用跑这个。

```powershell
# 预览：调用 config 里的取图脚本，只报告能补几张，不写任何文件
python "$SkillRoot\scripts\backfill_moments_comment_images.py" --raw-root <朋友圈raw根> --config <config.toml>
# 写入：先备份全部要改的 JSON，再逐份替换
python "$SkillRoot\scripts\backfill_moments_comment_images.py" --raw-root <朋友圈raw根> --config <config.toml> --apply --backup-dir <raw根之外的目录>
# 直接用脚本以前留下的报告与图片，不再调用脚本
python "$SkillRoot\scripts\backfill_moments_comment_images.py" --raw-root <朋友圈raw根> --report <报告.json> --images-dir <图片目录>
```

| 参数 | 说明 |
|---|---|
| `--raw-root` | 必填；朋友圈 JSON 与 `_media` 所在目录，只处理根级 `朋友圈导出_*.json` |
| `--config` / `--script` | 取图脚本从配置读，或直接指定 |
| `--report` + `--images-dir` | 用现成的报告（§8 协议）与图片目录，不能与上一行同用 |
| `--apply` + `--backup-dir` | 真正写入；备份目录不能在 raw 根里，已有不同内容的同名备份时拒绝写入 |

认评论、核图片、入 `_media` 的规则与 §8 相同。一次取图供全部 JSON 使用，图没变的 JSON 不改写，可放心重跑。任何一份 JSON 坏了就整批不写。写入时先备份，再把新文件全部备齐，一次决定、逐份换上；中途断了，下次带 `--apply` 运行会先把剩下的换完。

⚠ 这是唯一会改旧朋友圈 JSON 的工具，累积文件也改：只动 `comments[].images`，并把累积回执 `seen` 里指向被改版本的指纹一起更新，所以下次拉取不会把同一版本再存一遍。库里原本就有「没图」和「有图」两个版本的，补完会变成内容相同的两份，不影响使用。processed 不自动更新，补完重跑 `process_existing_raw.py`。

退出码：`0` = 完成且没有缺口（含预览）；`1` = 有图没补上，或处理失败；`2` = 参数或配置不对。恢复：把备份目录里的 JSON 复制回 raw 根，`_media` 里多出的图不用管。
