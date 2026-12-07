# invoice-adapter

统一电子发票适配层：4 方法协议 + 请求/结果模型 + MockInvoiceProvider + 超时/指数退避/幂等装饰器。
本单为「会员空间平台 · 回款与开票对接」工单的可运行交付物，全部依赖本地可装、全部测试离线可跑。

- 协议：issue / query / red_flush / download
- 实现：MockInvoiceProvider（本地生成虚构发票号、PDF、OFD），HttpInvoiceProvider（同一 JSON 契约的真实服务商薄适配）
- 适配层：RetryingInvoiceAdapter（调用超时、指数退避最多 3 次重试、request_no 幂等键、结构化错误码）
- 选择：环境变量 INVOICE_PROVIDER=mock|http
- 依赖：pydantic 2、httpx；HTTP 演示另需 fastapi/uvicorn。**不引入任何第三方开票 SDK。**

金额一律以「分」为整数存储，任何金额字段都是 int；税额按行计算 = 金额 × 税率，四舍五入（half-up）到分，
合计税额是各行已舍入税额之和，不做二次舍入。

## 1. 环境与安装

Windows / Linux 均可，Python 3.11+（本机实测 3.11.9）。

```powershell
python -m venv .venv
python -m pip install -r requirements-dev.txt
```

预期输出：以 `Successfully installed ...` 结尾，包含 fastapi、httpx、pydantic、pytest 及其版本号（版本随镜像变化）。

## 2. 一条命令跑完全部验证

```powershell
python scripts/verify.py
```

该脚本按顺序执行四项并汇总退出码：单元测试与端到端测试、AC 证据表、演示脚本、文档结构检查。
全部通过时最后一行是 `ALL CHECKS PASSED`，退出码 0；任一项失败即打印 `FAILED: <步骤>` 并以非 0 退出。

也可以分步跑：

```powershell
python -m pytest -q                          # 全量测试
python scripts/ac_evidence.py                # 生成 docs/checks/ac-states.log
python scripts/demo.py --out data/out        # 开票/查询/下载/红冲/超时演练
python scripts/pdf_check.py                  # PDF/OFD 结构校验（有 pypdf 则深检）
```

## 3. 验收标准对照

| AC | 内容 | 实现位置 | 验证入口 |
| --- | --- | --- | --- |
| AC1 | 4 个方法均有实现，成功与失败分支都有单测 | `invoice_adapter/mock.py` | `tests/test_mock_provider.py` |
| AC2 | 同一 request_no 重复 issue 只开 1 张 | `mock.issue` 幂等表 + `RetryingInvoiceAdapter.issue` 缓存 | `tests/test_adapter_retry.py::TestIdempotency` |
| AC3 | 注入超时后重试 3 次返回明确错误码，不无限重试 | `invoice_adapter/retry.py` | `tests/test_adapter_retry.py::TestBoundedRetry` |
| AC4 | 10 组明细行税额与期望值逐分相等 | `invoice_adapter/tax.py` + `samples.ROUNDING_CASES` | `tests/test_rounding_ac4.py` |

`docs/checks/ac-states.log` 是机器可读的证据表，固定字段 `AC | check | expected | actual | evidence`，
由 `scripts/ac_evidence.py` 现场执行生成，不是手写。

## 4. 目录

```
invoice_adapter/
  models.py         请求/结果模型（pydantic v2，金额全 int）
  protocol.py       InvoiceProvider Protocol（4 方法）
  errors.py         ErrorCode 枚举 + InvoiceError（含 retryable/attempts）
  validation.py     税号校验（18 位 + 校验位）、专票必填、明细一致性
  tax.py            half-up 分单位舍入
  mock.py           MockInvoiceProvider（含故障注入口）
  retry.py          超时/退避/幂等装饰器 + 调用日志
  http_provider.py  真实服务商薄适配（仅 httpx）
  factory.py        INVOICE_PROVIDER 选择
  pdf.py / ofd.py   文档生成（无第三方库）
  samples.py        10 组虚构样例明细
app/main.py         FastAPI 薄壳（HTTP 状态码映射）
tests/              pytest 用例
scripts/            验证、证据、演示脚本
docs/               VENDOR-INTEGRATION.md、checks/ac-states.log
```

## 5. 错误码

| 错误码 | 含义 | 可重试 |
| --- | --- | --- |
| `INVOICE_VALIDATION_ERROR` | 请求形状/接收方式不合法 | 否 |
| `INVOICE_BUYER_TAX_ID_INVALID` | 购方税号长度/字符/校验位不合法 | 否 |
| `INVOICE_BUYER_INFO_REQUIRED` | 专票缺少地址/电话/开户行/账号 | 否 |
| `INVOICE_LINE_INVALID` | 明细金额与数量×单价不符 | 否 |
| `INVOICE_LINE_TAX_MISMATCH` | 明细税额与金额×税率不符 | 否 |
| `INVOICE_IDEMPOTENCY_CONFLICT` | 同一 request_no 换了内容 | 否 |
| `INVOICE_REQUEST_NOT_FOUND` / `INVOICE_NOT_FOUND` | 受理号或发票号不存在 | 否 |
| `INVOICE_NOT_ISSUED` | 尚未开成，不能下载/红冲 | 否 |
| `INVOICE_FORMAT_UNSUPPORTED` | 只支持 pdf / ofd | 否 |
| `INVOICE_ALREADY_RED_FLUSHED` | 该票已红冲 | 否 |
| `INVOICE_CONFIG_ERROR` | 环境变量缺失或取值非法 | 否 |
| `INVOICE_PROVIDER_TIMEOUT` | 调用超过 deadline | 是 |
| `INVOICE_PROVIDER_UNAVAILABLE` | 服务商 5xx / 网络不可达 | 是 |
| `INVOICE_PROVIDER_REJECTED` | 服务商拒单或返回异常结构 | 否 |

## 6. 如何接入真实服务商

见 `docs/VENDOR-INTEGRATION.md`。要点：

1. 服务商若讲同一 JSON 契约，只配环境变量即可：`INVOICE_PROVIDER=http`、`INVOICE_BASE_URL`、`INVOICE_API_TOKEN`，
   可选 `INVOICE_HTTP_TIMEOUT`、`INVOICE_MAX_RETRIES`、`INVOICE_BACKOFF_BASE`。密钥只从环境变量读，不写进代码或配置文件。
2. 契约不同（签名、字段名、轮询策略）就继承 `HttpInvoiceProvider` 覆盖 `_headers` 与四个 payload 方法，
   或实现 `InvoiceProvider` 后用 `register_provider("vendor-name", builder)` 注册，`INVOICE_PROVIDER` 直接写该名字。
3. 上线前把真实服务商放进测试：`tests/test_http_provider.py` 用 `httpx.MockTransport` 复刻其报文，
   替换成 sandbox 地址即可，无需联网即可跑 CI。

## 7. 边界与已知缺口

- Mock 的发票号是本地生成的虚构号（`MOCK` + 日期 + 序号），不是税务系统真号；PDF/OFD 未签名，不能作为合法凭证。
- 红冲为一次性申请：已红冲再申请返回 `INVOICE_ALREADY_RED_FLUSHED`，不支持部分红冲与多次红冲。
  真实业务里的部分红冲、差额红冲需要服务商能力配合，见 `docs/VENDOR-INTEGRATION.md` 的「未覆盖」小节。
- 适配层的 request_no 幂等缓存是进程内的；多实例部署需要换成共享存储（Redis）或依赖服务商侧幂等。
  该缺口在文档中显式标注，不假装已跨进程。
- 调用超时用工作线程 + deadline 实现，能保证调用方不被卡住，但不能强杀底层阻塞 IO；
  真实服务商应同时配置 httpx 自身 timeout。
- 时区：发票日期取 UTC 日期。若业务要求按 Asia/Shanghai 出票日期，需要在 `MockInvoiceProvider` 注入 clock。

## 8. 测试结果

见 `docs/checks/` 下的日志与本文末尾的命令，数字以现跑为准，可复跑。

```powershell
python -m pytest -q
python scripts/verify.py
```

## 9. 对接点（与其他工单）

- 本单只提供发票能力，不落库、不发消息、不建表。调用方（回款模块）负责把 `request_no` 与回款单号对应起来，
  建议 `request_no` 直接用回款单号，天然获得幂等。
- HTTP 层 `app/main.py` 的四个路由是给平台内部调用的参考壳；真实服务里的鉴权、租户隔离（org_id/site_id）
  由平台网关负责，本单只在请求模型里保留 `org_id`、`site_id` 字段并原样传给服务商。
