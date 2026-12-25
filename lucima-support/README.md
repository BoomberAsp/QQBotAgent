# Lucima 技术支持

主智能体在有效的群聊或私聊请求内调用 `lucima_diagnose`。手册能解决的操作问题优先走 `lucima_manual`。主智能体先把图片转为脱敏报错短句，只提交 question、platform、version。禁止转发完整日志、链接或标识符。每轮最多一次，每个机器人进程内同一平台、机器人和用户每小时最多五次，进程重启清空计数。

## 数据与边界

- 独立 stdio MCP 域 support 先匹配 knowledge.json。每组关键词任选一项，组之间全部满足。只接受维护者核对过的答案，新增或修改时附上稳定的引用、复现条件和回归用例。不自动保存聊天、模型推断或报错。
- 未命中时由 MCP 服务读取 WebUI 专用模型配置，通过 0600 本地套接字发给一次性 SDK 进程。第三方模型会收到脱敏后的问题和检索到的源码片段。规则过滤无法识别所有敏感信息，需在进入工具前去除隐私。
- SDK 无内置工具，只开放字面搜索和命中上下文。每请求最多 8 轮、12 次有效检索。证据编号由进程映射到文件、行号和提交。引用只能证明读取过对应片段，不能证明推断正确。主智能体只给出可能原因与安全步骤，注意用户版本差异。不能查询实时日志、游戏账号或修改状态。
- snapshot.py 只读两个仓库 HEAD 中白名单内的普通文件。跳过超长行和疑似敏感行，保留行号。新增路径须人工审查。每次更新任一仓库后重新执行安装脚本生成快照。
- systemd 按连接启动临时身份，隐藏宿主家目录，应用只读挂载。依赖、快照、npm 缓存和 SDK 工作目录在数据盘。系统仅安装 socket 与 service 控制文件。每次构建生成独立 release，升级后可由管理员清理不用的旧版本和异常中断遗留的 work 目录。

## 上线

在 Ubuntu 服务器以 ubuntu 用户从仓库根执行。需要已挂载的数据盘、Node、npm 和原机器人虚拟环境。

```sh
bash lucima-support/install.sh
~/.virtualenvs/QQBotAgent/bin/python -B lucima-support/configure.py
```

初始化仅复用本机已有的指定 Qwen4 Max 供应商配置，并探测 Messages 接口，不覆盖已有独立配置。重启 WebUI 和主机器人加载新代码。在 WebUI 的模型配置中使用「Lucima 技术支持」测试和保存 HTTPS 兼容基址、模型名、密钥。字段独立，轮换密钥需同步更新此栏。保存后下次请求生效。清空配置仅用知识库。紧急停用源码查询可执行 `sudo systemctl disable --now lucima-support.socket`。回退可将数据盘的 app 链接指回已验证的 release，随后确认快照版本。仅用合成问题做上线验证，不向群里发送测试消息。

## 验证

在 QQBot 目录运行 `python -m pytest -q test_mcp_domains.py test_mcp_contract.py test_lucima_tools.py test_lucima_support.py`。包含真实 stdio 进程、知识库命中、重复调用、隐私拦截和模拟 Messages 探测，不需要在线密钥。
