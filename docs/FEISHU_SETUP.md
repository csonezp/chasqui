# 为 Chasqui 配置飞书机器人

## 完整权限集

要使用 **Chasqui 当前全部飞书功能**，在企业自建应用的**权限管理 → 批量导入/导出**中导入以下 JSON（[独立 JSON 文件](feishu-permissions.json)）。只需要这三项**应用身份权限**，不需要用户身份权限。

```json
{
  "scopes": {
    "tenant": [
      "im:message:send_as_bot",
      "im:message.p2p_msg:readonly",
      "im:resource"
    ],
    "user": []
  }
}
```

| 应用身份权限 | Chasqui 用它做什么 |
| --- | --- |
| `im:message:send_as_bot` | [发送](https://open.feishu.cn/document/server-docs/im-v1/message/create?lang=zh-CN)测试卡、单次战报、基线报告、定时周报/月报、告警及手动补发；[回复](https://open.feishu.cn/document/server-docs/im-v1/message/reply?lang=zh-CN)用户发来的指令。 |
| `im:message.p2p_msg:readonly` | 通过[接收消息事件](https://open.feishu.cn/document/server-docs/im-v1/message/events/receive?lang=zh-CN)接收发给机器人的私聊文本，处理 `帮助`、`状态`、`同步`、`周报`。不会读取用户的其他会话。 |
| `im:resource` | 通过[上传图片](https://open.feishu.cn/document/server-docs/im-v1/image/create?lang=zh-CN)接口上传单次战报与周/月复盘的高清长图（未开通时会自动降级为纯文字 Card 2.0 卡片）。 |

**权限导入不等于事件订阅。** 要让私聊指令生效，还要完成[机器人回调配置](#3-机器人回调配置)并发布应用版本。周报/月报由 Chasqui 本地调度，卡片随消息直接发送；不用申请飞书日历、通讯录、群消息或卡片管理权限。

## 1. 创建应用并选择渠道

1. 用接收战报的账号所在企业登录[飞书开发者后台](https://open.feishu.cn/app)，选择**创建企业自建应用**，在**添加应用能力**中添加**机器人**。
2. 要用全部功能，按上方 JSON [批量导入权限](https://open.feishu.cn/document/server-docs/application-scope/introduction?lang=zh-CN)，或在**开通权限 → 应用身份权限**中逐项搜索这三个标识。

如果只要机器人**私聊发高清战报图**，可以只开 `im:message:send_as_bot` 和 `im:resource`（不启用长连接）；若不申请 `im:resource`，战报会自动降级为原生文字卡片。如果只要**向群推送**，见文末的 Webhook 方案：它不需要自建应用权限，与自建应用私聊是二选一的渠道，不支持群内指令。

## 2. 在 Chasqui 填凭据和接收人

按 [README](../README.md) 启动 Chasqui，进入**系统设置 → 飞书 → 自建应用私聊**。

| 界面字段 | 填什么 |
| --- | --- |
| 应用 App ID / 应用 App Secret | 飞书开发者后台**凭证与基础信息**里，同一个应用的两项凭据。无需手动获取或填写访问令牌。 |
| 默认接收人 Open ID | **谁收战报**。填一个用户在当前应用下的 `ou_…`，不是群 ID、邮箱或其他应用查到的 ID。 |
| 启用飞书长连接消息指令 | **是否接受私聊指令**。只收战报时保持关闭。 |
| 允许发送指令的用户 Open ID 白名单 | **谁能操作 Chasqui**。启用指令时每行填一个 Open ID；个人使用就填自己的。默认接收人不会自动加入白名单；留空时谁的指令都不会执行。 |
| 看板详情跳转地址 | 可留空。要从手机打开详情，填手机能访问、且受密码保护的局域网或 Tailscale 地址。不要填 `localhost`，也不需要把看板暴露到公网。 |

**如何拿自己的 Open ID：** 在飞书 [API 调试台](https://open.feishu.cn/api-explorer/)切换到**刚创建的应用**，选「发送消息」接口，在「查询参数」将 `receive_id_type` 设为 `open_id`，点「快速复制 open_id」，选自己，再点「复制成员 ID」。不用实际发送请求，也不用为此申请通讯录权限。[官方图解](https://open.feishu.cn/document/platform-overveiw/basic-concepts/user-identity-introduction/open-id?lang=zh-CN)

点击**保存飞书配置**，保持 Chasqui 运行。App Secret、Webhook 地址和加签密钥只填在本机界面；默认保存在 `data/credentials/secrets.json`，是受文件权限保护的明文，不要贴到 GitHub、Issue 或截图里。

## 3. 机器人回调配置

**收私聊指令要配「事件配置」，不用配旁边的「回调配置」。** 如果只需要主动发战报，两个页签都可以跳过，直接发布应用。

需要收指令时，先在 Chasqui 的**系统设置 → 飞书**选「自建应用私聊」，填好应用凭据和指令白名单，打开「启用飞书长连接消息指令」并保存。保持服务运行，再到飞书开发者后台打开**该应用 → 事件与回调**：

| 后台位置 | 该怎么选 |
| --- | --- |
| 事件配置 → 订阅方式 | 选**使用长连接接收事件**并保存。连接由 Chasqui 主动发起，服务器只需能向飞书发起 HTTPS / WebSocket 连接，不需要公网入站端口。 |
| 事件配置 → 添加事件 | 以应用身份添加**消息与群组 → 接收消息 v2.0**（`im.message.receive_v1`）。机器人通过这个事件收到私聊中的 `帮助`、`状态` 等文本。 |
| 回调配置 → 添加回调 | **不用添加任何回调，也不用设置回调订阅方式。** Chasqui 的卡片按钮用于打开看板链接，没有注册「卡片回传交互」`card.action.trigger` 处理器。 |

**回调 URL 填什么？** 不填。如果看到必填的「请求地址」，请返回**事件配置 → 订阅方式**，确认没有选「将事件发送至开发者服务器」。Chasqui 没有接收飞书 HTTP 回调的路由，也不需要在本机填写 Verification Token 或 Encrypt Key。**看板详情跳转地址**是给人点击的；**群机器人 Webhook** 是 Chasqui 往群里发卡的地址，两者都不是回调地址。

**发布应用：** 在**版本管理与发布**创建版本，确认可用范围包含接收人和指令发送人，提交并按企业流程完成审核。修改机器人能力、权限或事件后也要发布新版本，随后按下节分别验证发卡和收指令。

飞书官方参考：[使用长连接接收事件](https://open.feishu.cn/document/server-docs/event-subscription-guide/event-subscription-configure-/request-url-configuration-case?lang=zh-CN) · [卡片回传交互（本项目不使用）](https://open.feishu.cn/document/feishu-cards/card-callback-communication?lang=zh-CN) · [发布自建应用](https://open.feishu.cn/document/develop-process/self-built-application-development-process?lang=zh-CN)。

## 4. 验证收发

| 验证 | 操作与成功标志 |
| --- | --- |
| 发卡 | 在**系统设置 → 飞书**点**保存并发送测试卡**。「已入发件箱」只代表排队；到**同步中心 → 飞书通知发件箱**确认状态为 `sent`，并在默认接收人的机器人私聊中看到测试卡。 |
| 收指令 | 在**系统设置 → 系统**确认「飞书长连接」为**长连接在线**。用白名单内的账号**私聊**机器人，发送纯文本 `帮助`，应在原会话收到指令列表。此测试不需要佳明凭据，也不会启动同步。 |

验证通过后，`状态` 可查询最近跑步及同步状态，`同步` 与定时同步均只导入触发前 24 小时内的新跑步。已有佳明活动 ID 的记录会直接跳过，包括曾从 ZIP 导入的记录。`周报` 会发起本周报告任务。**指令回复回到原会话，生成的战报卡片仍发给默认接收人。** 如需定时周报或月报，在飞书设置里另外开启，默认不定时推送。

遇到问题时，先区分是哪一边没有通：

- **搜不到机器人或发卡失败：** 核对版本是否已发布、接收人是否在可用范围、Open ID 是否来自当前应用；再看发件箱里的错误码。若显示 `uncertain`（超时待确认），先看飞书里是否已经收到，不要直接重发。
- **飞书提示「应用未建立长连接」：** 先确认 Chasqui 正在运行、长连接开关已保存、App ID 和 App Secret 属于正在配置的应用。在**系统设置 → 系统**查看长连接状态；若持续重连，检查运行主机能否连出飞书，再回后台保存订阅方式。不要为此开放公网端口。
- **测试卡到了，`帮助` 没回复：** 发卡不经过长连接。可在已登录的控制台查看 `GET /api/v1/feishu/ws/status`；`online` 只表示连接成功，不代表事件已订阅。再核对接收消息事件是否随版本生效、发送者是否在 Chasqui 白名单。群内 `@`、非文本消息和白名单外的消息都会被忽略。
- **能回复 `帮助`，但 `同步` 没拉到数据：** 飞书收发已通，查看机器人的回复和同步中心里的佳明授权、冷却或进行中的任务，不要再加飞书权限。

## 替代方案：只向群里推送

在目标群的**群设置 → 群机器人**添加**自定义机器人**，复制 Webhook 地址，建议在机器人安全设置中开启**签名校验**。在 Chasqui 选择**群机器人 Webhook**，填入地址；若开启了签名校验，把对应密钥填入**安全加签密钥**（不是 App Secret）。点**保存并发送测试卡**，在目标群确认收到。这个渠道不接收指令，群成员都能看到推送的训练摘要，请先确认受众。[飞书自定义机器人指南](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot?lang=zh-CN)
