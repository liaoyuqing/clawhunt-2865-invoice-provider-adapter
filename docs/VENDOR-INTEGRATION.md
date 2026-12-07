# 接入真实电子发票服务商

本文件说明如何把本适配层接到真实服务商（例如百望、航信、航天信息云、票易通等第三方开票平台），
以及本单**没有**覆盖的部分，避免验收方误判能力边界。

## 1. 契约分层

适配层把「业务语义」与「服务商传输细节」分开：

```
调用方（回款模块）
      │  IssueRequest / QueryResult / RedFlushResult
      ▼
RetryingInvoiceAdapter      超时 · 指数退避(≤3) · request_no 幂等 · 错误码
      │
      ▼
InvoiceProvider (Protocol)  issue / query / red_flush / download
      │
      ├── MockInvoiceProvider        本地假开票，用于联调与端到端桩
      └── HttpInvoiceProvider        真实服务商（同一 JSON 契约）
```

业务代码只依赖 `InvoiceProvider` 与模型，不依赖任何具体服务商的 SDK 或字段名。

## 2. 同一 JSON 契约的服务商：只配环境变量

服务商若接受下面四个端点，直接切换即可：

| 方法 | 端点 | 请求 | 响应关键字段 |
| --- | --- | --- | --- |
| issue | `POST /v1/invoices` | IssueRequest 的 JSON | `request_no`、`status`、`accepted_at`、`invoice_no`、`issue_date`、`pdf_url`、`ofd_url` |
| query | `GET /v1/invoices/{request_no}` | — | `status` 为 `processing/issued/failed`，`issued` 时带票号、日期、PDF/OFD 地址 |
| red_flush | `POST /v1/invoices/{invoice_no}/red-flush` | `{"reason": "..."}` | `red_invoice_no`、`status`、`applied_at` |
| download | `GET /v1/invoices/{invoice_no}/file?format=pdf` | — | 文件二进制 |

环境变量：

```text
INVOICE_PROVIDER=http
INVOICE_BASE_URL=https://vendor.example.com
INVOICE_API_TOKEN=<从密钥管理注入>
INVOICE_HTTP_TIMEOUT=10
INVOICE_MAX_RETRIES=3
INVOICE_BACKOFF_BASE=0.05
```

密钥只从环境变量读，代码与仓库里没有任何默认口令或 token 字面量。

## 3. 契约不同的服务商：两种扩展方式

**方式一（推荐，改动最小）**：继承 `HttpInvoiceProvider`，覆盖鉴权头与四个 payload 方法。

```python
from invoice_adapter import HttpInvoiceProvider, register_provider


class AcmeInvoiceProvider(HttpInvoiceProvider):
    def _headers(self) -> dict:
        # 服务商要求 HMAC 签名、时间戳等，都在这里实现
        return {"authorization": "Token " + self._token, "content-type": "application/json"}


def build(options: dict):
    return AcmeInvoiceProvider(
        base_url=options["base_url"], token=options["token"], timeout=options.get("timeout", 10)
    )


register_provider("acme", build)
```

之后 `INVOICE_PROVIDER=acme` 即可。`register_provider` 在 `invoice_adapter/factory.py` 里，
无需修改本文件以外的任何代码。

**方式二（彻底自研）**：实现 `InvoiceProvider` 的四个方法，自行处理 HTTP、签名、轮询。
只要返回模型一致，适配层的重试、超时、幂等仍然生效。

## 4. 对接时必须对齐的口径

1. **金额单位**：本层所有金额是「分」的整数。服务商若用「元」的两位小数，转换要在 provider 内完成，
   不要在业务层做。转换用 `Decimal(str(value))`，禁止直接用 float 相乘。
2. **税额算法**：本层按行舍入（half-up 到分），合计是各行之和。若服务商按合计再舍入，
   逐分比对会出现 1 分差异，需要在 provider 里明确采用哪一方的算法，并在文档写清。
3. **幂等键**：`request_no` 建议直接用回款单号。服务商若不支持幂等键，必须由适配层缓存
   （单实例可用内存；多实例用 Redis，见下方缺口）。
4. **状态机**：`processing -> issued | failed`。真实服务商常是异步出票，`issue` 返回受理号后，
   由调用方按自己的节奏轮询 `query`；本层不内置定时轮询器，避免与平台调度冲突。
5. **专票字段**：数电专票必填购方地址、电话、开户行、账号。本层在 `validate_buyer_block` 里硬校验，
   服务商侧若更严（例如要求购方地址精确到门牌），报错信息会带 `missing` 列表，直接对应字段名。
6. **红冲**：本层只支持「整票一次性红冲」。部分红冲、差额红冲、多次红冲不在本单范围。

## 5. 明确未覆盖（不假装已实现）

| 项 | 现状 | 建议 |
| --- | --- | --- |
| 部分红冲 / 差额红冲 | 未实现，`red_flush` 只接受整票 | 服务商支持时新增 `red_flush_partial` 模型与端点 |
| 跨进程幂等 | 适配层幂等缓存是进程内 dict | 多实例部署换 Redis，键为 `invoice:idem:<request_no>` |
| 发票查验（真伪） | 未实现 | 单独工单，接税务查验接口 |
| 开票结果回调 | 未实现（只做轮询） | 服务商有 webhook 时新增 `POST /api/invoices/callback` |
| 电子签章 | Mock PDF/OFD 未签名 | 真实服务商返回已签章文件，本层原样透传 |
| 多税号主体 | 只按单主体设计 | 多主体需在 provider 上增加税号维度配置 |

## 6. 上线前的最小检查单

1. `python scripts/verify.py` 全绿。
2. 用 `httpx.MockTransport` 复刻服务商真实报文，补 3 个用例：成功、业务拒绝、5xx。
3. 在 sandbox 环境跑一次真实 `issue -> query -> download -> red_flush`，把响应存成脱敏样例。
4. 确认密钥只从环境变量注入，仓库里 grep 不到 token 字面量。
5. 确认调用方给 `request_no` 赋值规则稳定（建议等于回款单号）。
