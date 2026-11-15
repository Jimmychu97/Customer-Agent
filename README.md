# Agent-Customer

电商AI客服桌面应用程序，基于 PyQt6 构建，支持拼多多平台 WebSocket 实时消息接收，集成 AI 大模型实现智能自动回复。

## 功能特性

- **多渠道支持**：支持拼多多平台 WebSocket 实时消息接收
- **AI 智能回复**：基于自研 Agent 框架（不依赖 Agno），多轮工具调用 + 会话上下文管理
- **AI 主动推荐**：客服代理可主动获取商品列表、发送商品卡片给用户
- **双知识库体系**：客服知识库（售前/售后/商品解答）+ 产品知识库（LLM提取），AI优先检索知识库回答
- **商品知识自动同步**：从拼多多 API 拉取商品列表，调用多模态 LLM 提取产品知识入库
- **双验机平台支持**：核销完成后按设备类型自动路由——苹果设备走真心验机（iunlock8.com），安卓设备走 GSX 验机（gkdt.com），查询报告并生成简析发送给用户
- **关键词转人工**：自动识别用户意图，支持关键词触发转人工服务
- **消息队列处理**：异步消息队列 + 处理器链，支持高并发场景
- **自动重连机制**：WebSocket 连接支持断线自动重连和心跳检测

### AI Agent 可用工具

| 工具名称 | 功能描述 |
|----------|----------|
| `search_customer_service_knowledge` | 搜索客服知识库（售前咨询、商品解答、售后政策等） |
| `get_product_knowledge` | 查询指定商品的详细知识（成分、规格、用法、价格等） |
| `get_shop_products` | 获取店铺商品列表 |
| `send_goods_link` | 向用户发送商品卡片链接 |
| `transfer_conversation` | 转接会话给人工客服 |

---

## 环境要求

- Python >= 3.11
- Windows 操作系统
- uv 包管理器（见下方安装说明）

---

## 新电脑部署步骤

### 第一步：安装 Python

前往 [https://www.python.org/downloads/](https://www.python.org/downloads/) 下载 **Python 3.11 或以上版本**，安装时勾选 **Add Python to PATH**。

验证安装：
```bash
python --version
```

### 第二步：安装 uv

```bash
pip install uv
```

验证安装：
```bash
uv --version
```

### 第三步：克隆或复制项目

将项目文件夹复制到新电脑，进入项目根目录：
```bash
cd Customer-Agent
```

### 第四步：安装项目依赖

```bash
uv sync
```

> 如果报 `invalid peer certificate: UnknownIssuer`（公司网络做了 SSL 解密），
> 请不要改依赖，而是让 uv 使用本机证书库：项目根目录已经带有 `uv.toml`
> （`system-certs = true`），确认该文件存在即可；也可以临时用
> `uv sync --system-certs`。详见「常见问题」。

### 第五步：安装 Playwright 浏览器

> **必须执行**，用于拼多多账号自动登录和 Cookie 刷新，缺少此步骤将导致 WebSocket 无法收到消息。
``` 
 如果安装不行就执行这个.
.venv\Scripts\python.exe -m playwright install chromium
```bash
uv run playwright install chromium
```

### 第六步：启动应用

```bash
python app.py
uv run python app.py
```

首次运行会自动在项目根目录生成 `config.json` 配置文件。

---

## 配置说明

启动后进入**设置页**完成以下配置，或直接编辑项目根目录的 `config.json`：

| 配置项 | 说明 | 必填 |
| --- | --- | --- |
| `llm.api_base` | LLM API 地址（如 `https://api.deepseek.com/v1`） | ✅ |
| `llm.api_key` | LLM API 密钥 | ✅ |
| `llm.model_name` | 模型名称（如 `deepseek-chat`） | ✅ |
| `gsx.appid` | GSX 验机平台 AppID（gkdt.com 个人中心获取） | ✅ |
| `gsx.secret` | GSX 验机平台 AppSecret | ✅ |
| `zhenxin_api.apikey` | 真心验机平台 API Key（iunlock8.com 获取） | 苹果设备必填 |
| `business_hours` | AI客服工作时间（默认 08:00-23:00） | 可选 |
| `prompt.instructions` | AI 客服行为指令 | 可选 |

支持任何 OpenAI 兼容接口，例如：

| 模型服务 | api_base | model_name |
|---|---|---|
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| 豆包（火山引擎） | `https://ark.cn-beijing.volces.com/api/v3` | `doubao-seed-1-6-flash-250828` |
| Kimi | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` |

---

## 首次使用流程

1. **登录拼多多账号**：在「账号管理」页面添加账号，输入手机号和密码登录，获取 Cookie
2. **同步商品 SKU**：在「商品管理」页面点击「同步所有商品SKU」，同步完成后按需填写以下列：
   - **ServerId**：GSX 验机接口编码（安卓设备填写）
   - **真心ServerId**：真心验机接口编码 `sid`（苹果设备填写）
   - **设备类型**：决定走哪个验机平台

     | 填写值 | 含义 | 走哪个验机接口 |
     |--------|------|----------------|
     | `apple` | 苹果设备 | 真心验机 API（需填「真心ServerId」） |
     | `android` | 安卓设备 | GSX 验机 API（需填「ServerId」） |
     | 其他/空 | 不识别，存 null | 默认走 GSX |

   - **服务模式**（决定顾客下单后向他要什么）：

     | 取值 | 含义 | AI 会向顾客要 |
     |------|------|---------------|
     | 卡券核销 | 该商品走卡券核销 | 卡券号 + 序列号/IMEI |
     | 仅发货 | 无物流发货，拍下即发 | 只要序列号/IMEI，**绝不要卡券** |
     | 二选一兼容 | 两种都支持 | 给卡券就核销、只给序列号就发货 |
     | 未配置（默认） | 还没决定 | 按二选一处理，**不会**主动要卡券 |

     新同步的商品默认「未配置」；已有商品保持原值，可在「商品管理」页逐项调整。
     判定以「顾客这一单的商品」为准（订单卡 / 订单号 / 后台待发货单），
     判定不出来才按二选一处理，所以仅发货商品不会被误要卡券。
3. **录入客服知识**：在「知识库管理」页面添加客服知识（售前咨询话术、商品说明、售后政策等）
4. **配置关键词**：在「关键词管理」页面配置触发转人工的关键词
5. **启动自动回复**：在「自动回复」页面选择账号，点击启动

---

## 抓包：采集订单查询与发货接口

`scripts/capture_mms_api.py` 会打开一个**已登录**的商家后台真实浏览器窗口，由你亲手点击页面，
脚本把期间所有发往 `mms.pinduoduo.com` 的 XHR/fetch/document 请求与响应录制下来，用于编写
订单查询与发货接口（脚本自身不含任何硬编码接口路径，接口完全由抓包结果决定）。

```cmd
uv run python scripts/capture_mms_api.py --account 13676048541
:: 非交互（脚本调用）：给一个停止信号文件，出现即收尾
uv run python scripts/capture_mms_api.py --account 13676048541 --stop-file temp/_stop
echo > temp/_stop
```

- 浏览器打开后按提示操作：① 点开【订单查询】看清待发货列表 ② 对其中一单点【发货】并完成 ③ 回到终端按 Enter 结束录制
- `--out <目录>` 指定产物目录（默认 `temp/capture_<时间戳>`）；`--url` 改起始页；`--timeout <秒>` 改超时（默认 1800）
- `--self-check` 只校验环境（账号目录 / 输出目录 / 可写 / Playwright / URL），不启动浏览器，可用于部署验收
- 自动化/非交互运行：加 `--stop-file <路径>`，录制中途 `echo > <路径>` 即可结束；此时脚本不再等待 Enter，判断文件存在后自动删除，避免下次误触发
- 浏览器就绪会单独打印一行 `READY <产物目录绝对路径>`（`flush=True`），可用它判断何时开始点击页面

产物：

- `raw.jsonl`：一行一条记录，字段为 `seq / ts / method / url / req_headers / req_body / status / resp_body / resource_type`，录制过程中边录边写
- `summary.md`：接口清单（Method、去掉 query 的 URL、次数、状态码、疑似用途）+ 逐个接口详情（是否需要 anti-content、请求体与响应体样例、响应体顶层字段）

读 `summary.md` 的方法：先在「接口清单」按「疑似用途」定位订单列表 / 订单详情 / 发货三类接口，
再到「逐个接口详情」比对请求体与响应体字段，据此确定参数名与返回结构；响应体超过 200KB 会截断并标记 `truncated`。

隐私说明：`req_headers` 中的 `cookie`、`anti-content`、`anti_content`、`authorization`、`token` 等敏感值已替换为 `***`；
响应体按接口契约原样保留，抓包文件请勿外传。

---

## 常见问题

**Q：`uv run python app.py` 报 `invalid peer certificate: UnknownIssuer`？**

现象：`Failed to download propcache==0.4.1` → `client error (Connect)` → `invalid peer certificate: UnknownIssuer`。

原因：公司网络/杀毒软件对 HTTPS 做 TLS 中间人解密，其根证书只装在本机 Windows
证书库里，而 uv 默认用内置的 Mozilla 根证书列表校验，因此不认识这张根证书。
跟网络能不能通、镜像源坏没坏都没有关系（同一个地址用系统证书库校验是 200）。

解决（任选其一）：
- 项目根目录的 `uv.toml` 已配置 `system-certs = true`，直接 `uv sync` 即可；
- 临时执行 `uv sync --system-certs` 或 `uv run --system-certs python app.py`；
- 设置环境变量 `UV_SYSTEM_CERTS=1`。

排查确认：
```bash
curl.exe --ssl-no-revoke -o NUL -w "%{http_code}\n" https://mirrors.aliyun.com/pypi/web/simple/   # 200
curl.exe -o NUL -w "%{http_code}\n" https://mirrors.aliyun.com/pypi/web/simple/                    # 000（证书报错）
```

**Q：启动后收不到消息？**
- 检查 Cookie 是否有效，在账号管理页重新登录
- 确认已执行 `uv run playwright install chromium`
- 查看 `logs/app.log` 日志，搜索 `会话已过期` 关键字

**Q：AI 回复不准确？**
- 在知识库管理页补充相关客服知识内容
- 在设置页调整 `prompt.instructions` 行为指令

**Q：GSX 验机报告查询失败？**
- 确认 `config.json` 中 `gsx.appid` 和 `gsx.secret` 已正确配置
- 确认商品管理页的 ServerId 列已填写对应的 GSX 接口编码
- 确认商品管理页的「设备类型」列填写为 `android` 或留空

**Q：真心验机报告查询失败？**
- 确认 `config.json` 中 `zhenxin_api.apikey` 已正确配置
- 确认商品管理页的「真心ServerId」列已填写对应的 `sid` 编码
- 确认商品管理页的「设备类型」列填写为 `apple`

---

## 构建 Windows 可执行文件

如需打包为独立 exe（无需安装 Python 即可运行）：

```bash
python scripts/build_win_exe.py --clean
```

打包产物位于 `dist/AgentCustomer/` 目录，直接复制到目标电脑运行即可。

---

## 项目结构

```
Customer-Agent/
├── Agent/                  # AI 代理模块（自研 Agent 框架）
│   └── CustomerAgent/
│       ├── custom/         # LLM 客户端、会话管理、工具执行器
│       └── tools/          # Agent 工具集
├── Channel/                # 渠道集成
│   └── pinduoduo/
│       ├── core/           # 连接、生命周期、消息处理
│       └── utils/API/      # 拼多多 API 封装
├── Message/                # 消息处理（队列 + 处理器链）
│   ├── core/               # consumer / handlers / queue
│   └── handlers/           # 预处理器、AI、关键词、核销处理器
├── bridge/                 # 渠道与消息处理桥接层
├── core/                   # 核心服务（DI 容器、连接状态）
├── database/               # 数据库（SQLAlchemy + 知识服务 + 商品同步）
├── ui/                     # PyQt6 用户界面
├── utils/                  # 工具模块（日志、路径等）
├── scripts/                # 构建脚本
├── config.json             # 运行时配置文件（首次运行自动生成）
└── app.py                  # 应用入口
```

## 部署后自检（每次更新必跑）

「部署了就不行」基本都是一个原因：目录没同步全（历史上 `bridge/`、`scripts/` 漏复制），
新代码撞旧实现，程序照常启动、业务静默失败。现在部署脚本会自动拦住这一类问题。

```bat
:: 一条命令看这次部署行不行
自检.bat            :: 等于 python scripts\selfcheck.py（全量，约 1 分钟）
自检.bat quick      :: 只看部署完整性 + 真实单回放，跳过回归测试
```

`scripts/selfcheck.py` 检查 6 项：

| # | 检查 | 拦的是什么 |
|---|------|-----------|
| 1 | `doctor.py`：关键文件 + 关键符号 + 数据库表 | 混合部署（新 Message/ 撞旧 database/） |
| 2 | `compileall` 全量编译 | 语法坏掉的文件 |
| 3 | 关键模块 import 冒烟 | 导入期就崩（依赖缺失、循环引用） |
| 4 | `sim_order_flow.py`：回放线上真实一单 | 40002 → 浏览器兜底 → 发货 → 出报告 这条链断了 |
| 5 | `scripts/test_*.py` 全跑（17 个） | 功能回归 |
| 6 | 日志体检 + 运行实例能力探测 | 消息记录能力缺失、发货被跳过、风控频次 |

`一键更新到运行目录.bat` 现在的流程是：**备份 → 复制（含 bridge/scripts）→ 自检 --quick →
自检不过就不启动**，不会再"部署完一启动就废"。

## 技术栈

| 类别 | 技术 |
|------|------|
| UI 框架 | PyQt6 + pyqt6-fluent-widgets |
| AI 框架 | 自研 Agent 框架 + OpenAI 兼容 API |
| 数据库 | SQLAlchemy + SQLite |
| 中文分词 | jieba（知识库检索） |
| Token 统计 | tiktoken |
| 异步通信 | asyncio + websockets |
| 浏览器自动化 | Playwright（拼多多登录/Cookie刷新） |
| 文档解析 | pypdf + python-docx + openpyxl + xlrd |
| 日志 | Loguru |
| 配置 | Pydantic |

## License
## 代理地址
http://admin:Asd123123@43.139.22.120:3128
MIT
