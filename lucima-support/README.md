# Lucima 技术支持

主智能体在有效的群聊或私聊请求内调用 `lucima_diagnose`。手册能解决的操作问题优先走 `lucima_manual`。主智能体先把图片转为脱敏报错短句，仅传 question 和识别到的平台、版本及渠道信息。禁止转发完整日志、链接或标识符。每轮最多一次，每个机器人进程内同一平台、机器人和用户每小时最多五次，进程重启清空计数。

## 数据与边界

- 独立 stdio MCP 域 support 通过版本检查后，优先查询功能索引与适用的 knowledge.json 条目。每组关键词任选一项，组之间全部满足。只接受维护者核对过的答案，新增或修改时附上稳定的引用、复现条件和回归用例。不自动保存聊天、模型推断或报错。
- 未命中时由 MCP 服务读取 WebUI 专用模型配置，通过 0600 本地套接字发给一次性 SDK 进程。第三方模型会收到脱敏后的问题和检索到的源码片段。规则过滤无法识别所有敏感信息，需在进入工具前去除隐私。
- SDK 无内置工具，只开放 list_versions、search、context、compare_versions 和 search_changelog。每请求最多 8 轮、12 次有效检索。证据编号由进程映射到文件、行号和提交。引用只能证明读取过对应片段，不能证明推断正确。主智能体只给出可能原因与安全步骤，注意用户版本差异。不能查询实时日志、游戏账号或修改状态。
- snapshot.py 仅读取两个仓库 HEAD 和 releases.json 指定的官方提交中白名单内的普通文件。跳过超长行和疑似敏感行，保留行号。新增路径须人工审查。每次更新任一仓库后重新执行安装脚本生成快照。
- systemd 按连接启动临时身份，隐藏宿主家目录，应用只读挂载。依赖、快照、npm 缓存和 SDK 工作目录在数据盘。系统仅安装 socket 与 service 控制文件。每次构建生成独立 release，升级后可由管理员清理不用的旧版本和异常中断遗留的 work 目录。

## 版本与差异

- platform 是提问涉及的产品平台。仅机器人功能使用 qq。edition 区分 official、enhanced、bot 和 unknown。version、compare_version 是工具版本号。build_id 仅接受 7 至 40 位十六进制提交前缀。version_source 标记本人描述、截图、日志、上下文或推断。没有可靠版本时保留空值，不根据他人的聊天推断。
- 机器人只看当前部署，客户端不查 QQ 桥接文件。未知渠道的 1.3.8 同时参考官方与增强版。未知版本按条件转述。未知构建或版本冲突时追问，不套用服务器实现。用户明确比较两个官方版本时必须引用双方证据。
- snapshot.json 保存一份基线和桥接文件。每个 official-*.json.gz 只描述相对于同一脱敏基线的行区间替换、文件增删。运行时按请求在内存还原最多两个官方版本，结束后释放。按内容校验和及请求的 generation 拒绝错配，不自动改查别的版本。
- `manifest.latest` 只表示源码索引覆盖的最高版本。GitHub Releases 只列出该页公开的安装包。回答能否更新时，引导用户在「关于我们 → 检查更新」核实所在平台和渠道，不按这两类记录建议升降级。
- 四段版本保留全号。在 `QQBot/services/lucima_distribution.py` 的 `TEST_BASES` 中登记已确认的测试系列，`THIRD_PARTY` 单独记录已确认由第三方维护的完整版本号。新增系列需独立确认，不能沿用其他系列同一尾号的归属。未核实的四段号不查前三段对应的正式版修复。
- 发布时在 releases.json 登记完整提交号。features.json 里的审核条目必须能在最新官方 CHANGELOG.md 对应章节定位。对于日志没有记录的版本，仍通过 backend/version.py 检查实际版本。知识条目可设置 editions 和 versions 白名单。
- 先在包含所有提交的机器上执行下列命令，输出目录应独立于源码仓库。

```sh
python3 -B lucima-support/snapshot.py --bot . --lucima "$LUCIMA_REPO" --output "$CATALOG_DIR/snapshot.json"
node lucima-support/versions.mjs "$CATALOG_DIR"
CATALOG_DIR="$CATALOG_DIR" node --test lucima-support/*.test.mjs
```

当服务器缺少历史 Git 对象时，通过可信通道传输 manifest.json 与六份 official-*.json.gz 并核对传输摘要。部署时设置 LUCIMA_REUSE_CATALOG 为该目录或已验证的上一版 app 目录。目录须来自可信构建且基线内容完全一致。安装脚本会重新生成实际桥接快照并验证全部补丁。更换基线后必须重新生成补丁。安装包依赖及锁文件无变化时复用只读依赖文件。不要直接改动共享 node_modules。

## 上线

在 Ubuntu 服务器以 ubuntu 用户从仓库根执行。需要已挂载的数据盘、Node、npm 和原机器人虚拟环境。

```sh
bash lucima-support/install.sh
~/.virtualenvs/QQBotAgent/bin/python -B lucima-support/configure.py
```

初始化仅复用本机已有的指定 Qwen4 Max 供应商配置，并探测 Messages 接口，不覆盖已有独立配置。重启 WebUI 和主机器人加载新代码。在 WebUI 的模型配置中使用「Lucima 技术支持」测试和保存 HTTPS 兼容基址、模型名、密钥。字段独立，轮换密钥需同步更新此栏。保存后下次请求生效。清空配置仅用知识库。紧急停用源码查询可执行 `sudo systemctl disable --now lucima-support.socket`。回退可将数据盘的 app 链接指回已验证的 release，随后确认快照版本。仅用合成问题做上线验证，不向群里发送测试消息。

## 验证

在 QQBot 目录运行 `python -m pytest -q test_mcp_domains.py test_mcp_contract.py test_lucima_tools.py test_lucima_support.py test_lucima_versions.py`。包含真实 stdio 进程、知识库命中、重复调用、隐私拦截和模拟 Messages 探测，不需要在线密钥。

## 排障日志

SDK 进程向 systemd journal 写入单行 JSON。知识库直接命中时不会启动 SDK，先在机器人审计记录里核对 lucima_diagnose 的执行时间。查看最近 20 分钟的子代理记录可用以下命令。

```sh
sudo journalctl -u 'lucima-support@*' --since '20 minutes ago' -o cat --no-pager | grep '^lucima-support {'
```

同一请求的事件共享随机 trace。按 trace 过滤可分开并发请求。elapsed_ms 从进程内初始化开始计算。保留期限及访问控制沿用系统 journal。

- begin 记录平台、版本匹配状态和主版本、参照版本。search 命中位置携带 release。
- search 只记录固定词表匹配出的 keywords。空数组表示关键词未收录。hits 是实际返回数，每文件最多 3 条、单次最多 7 条。cap_reached 表示触及上限。locations 给出内部证据编号、相对文件名和命中行号。
- context 的 from 指向原证据，found 表示能否解析，location 给出新证据。budget_exhausted 仅在尝试超额检索时写一次。
- finish 记录状态、终止阶段、总耗时、搜索次数和上下文次数。retrieval 区分 no_search、no_hits 和 hits。validation 区分未校验、缺字段、引用类型错误、空引用、编号格式错误、未知编号和通过。结合 accepted、unknown、malformed 和 available 核查原因。通过校验仅说明引用可追溯。

例如 status=no_evidence、retrieval=hits、validation=refs_empty 表示已返回源码命中，但模型没有给出引用。日志不保存用户标识、问题、原始检索词、源码片段、模型回复或异常正文。更新后从仓库根执行安装脚本发布整套快照与运行文件。离线测试在本目录运行 `node --test journal.test.mjs`。
