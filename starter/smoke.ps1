<#
.SYNOPSIS
    接口冒烟测试：服务起来之后，逐条验契约里承诺的行为。

.DESCRIPTION
    只依赖 PowerShell 自带 cmdlet（5.1 也能跑），不改仓库、不写临时文件。
    每条用例打印 PASS/FAIL，最后给出汇总；有 FAIL 时退出码为 1。

    用法：
        1) 另开一个窗口启动服务
           .\.venv\Scripts\python.exe -m uvicorn kbqa.server:app --port 8000
        2) 在 starter 目录下
           .\smoke.ps1
           .\smoke.ps1 -Base http://127.0.0.1:8000

.NOTES
    覆盖：健康检查 / 数据质量 / 指标汇总 / 指标按天 / 检索 / 问答 / 链路追踪
          以及 400、404、413、422 四条错误分支和安全响应头。
#>

param(
    [string]$Base = "http://127.0.0.1:8000",
    # 服务端设了 KBQA_API_TOKEN 时就传这个（默认读同名环境变量），
    # 不设则为空，脚本按"无鉴权"模式跑。
    [string]$Token = $env:KBQA_API_TOKEN
)

$ErrorActionPreference = "Stop"
$script:Pass = 0
$script:Fail = 0

#: 7.x 有 -SkipHttpErrorCheck，4xx/5xx 不抛异常，自己读状态码最省事。
#: 5.1 没有这个开关，只能在 catch 里从 WebException 里挖。
$script:SkipErrorCheck = $PSVersionTable.PSVersion.Major -ge 6
$script:Token = $Token

# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

function Invoke-Api {
    <# 发一个请求，无论成功失败都返回 @{ Status; Text }。 #>
    param(
        [string]$Method = "GET",
        [string]$Path,
        $Body = $null,
        [hashtable]$Headers = @{},
        # 置位时不自动带 Token，用来验 401 分支。
        [switch]$NoAuth
    )

    if ($script:Token -and -not $NoAuth -and -not $Headers.ContainsKey("Authorization")) {
        $Headers = @{} + $Headers
        $Headers["Authorization"] = "Bearer " + $script:Token
    }

    $params = @{
        Method     = $Method
        Uri        = $Base + $Path
        Headers    = $Headers
        UseBasicParsing = $true
    }
    if ($script:SkipErrorCheck) { $params.SkipHttpErrorCheck = $true }
    if ($null -ne $Body) {
        $json = if ($Body -is [string]) { $Body } else { $Body | ConvertTo-Json -Compress -Depth 6 }
        $params.ContentType = "application/json; charset=utf-8"
        # 必须自己给字节：直接传字符串时 PowerShell 5.1 按 Latin-1 发，中文会变乱码。
        $params.Body = [System.Text.Encoding]::UTF8.GetBytes($json)
    }

    try {
        $resp = Invoke-WebRequest @params
        return @{
            Status  = [int]$resp.StatusCode
            Text    = $resp.Content
            Json    = $null
            Headers = $resp.Headers
        }
    } catch {
        # 走到这里只剩两种情况：连不上，或者是 5.1 遇到 4xx/5xx。
        $response = $_.Exception.Response
        if (-not $response) { throw }

        # 5.1 已经把响应流读空了，只剩 ErrorDetails.Message 里有正文；
        # 7.x 走不到这里（上面有 -SkipHttpErrorCheck）。
        $text = ""
        if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            $text = $_.ErrorDetails.Message
        } else {
            $stream = $response.GetResponseStream()
            if ($stream) {
                $reader = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::UTF8)
                $text = $reader.ReadToEnd()
                $reader.Dispose()
            }
        }
        return @{
            Status  = [int]$response.StatusCode
            Text    = $text
            Json    = $null
            Headers = $response.Headers
        }
    }
}

function Get-Json {
    param($Response)
    if ([string]::IsNullOrWhiteSpace($Response.Text)) { return $null }
    return $Response.Text | ConvertFrom-Json
}

function Assert-True {
    # 故意不标 [bool]：断言里常直接传字段值（字符串、数字、数组），
    # 标了 bool 会让 PowerShell 在转换上直接抛参数绑定错误，淹掉真正的失败原因。
    param($Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Assert-Equal {
    param($Actual, $Expected, [string]$What)
    if ($Actual -ne $Expected) {
        throw ("{0}：期望 {1}，实际 {2}" -f $What, $Expected, $Actual)
    }
}

function Check {
    <# 跑一条用例，捕获异常记为 FAIL，不中断后续用例。 #>
    param([string]$Name, [scriptblock]$Test)

    try {
        & $Test
        Write-Host ("  PASS  " + $Name) -ForegroundColor Green
        $script:Pass++
    } catch {
        Write-Host ("  FAIL  " + $Name) -ForegroundColor Red
        Write-Host ("        " + $_.Exception.Message) -ForegroundColor DarkRed
        $script:Fail++
    }
}

# ---------------------------------------------------------------------------
# 前置：服务得活着
# ---------------------------------------------------------------------------

Write-Host ""
Write-Host ("冒烟目标：" + $Base) -ForegroundColor Cyan
Write-Host ""

$probe = $null
try {
    $probe = Invoke-Api -Path "/api/health"
} catch {
    Write-Host "服务没连上。先在另一个窗口执行：" -ForegroundColor Yellow
    Write-Host "  .\.venv\Scripts\python.exe -m uvicorn kbqa.server:app --port 8000" -ForegroundColor Yellow
    exit 1
}
if ($probe.Status -ne 200) {
    Write-Host ("服务返回 " + $probe.Status + "，先修服务再冒烟。") -ForegroundColor Yellow
    exit 1
}

$health = Get-Json $probe
$today = $health.today
$totalChunks = [int]$health.kb_chunks

# ---------------------------------------------------------------------------
# 1. 健康检查与数据质量
# ---------------------------------------------------------------------------

Write-Host "[1/6] 健康检查与数据质量" -ForegroundColor Cyan

Check "GET /api/health 返回 ok，且索引非空" {
    Assert-Equal $probe.Status 200 "状态码"
    Assert-Equal $health.status "ok" "status"
    Assert-True ($health.kb_docs -gt 0) "kb_docs 应该大于 0"
    Assert-True ($totalChunks -gt 0) "kb_chunks 应该大于 0"
}

Check "GET /api/data_quality 与 health 的清洗口径一致" {
    $r = Invoke-Api -Path "/api/data_quality"
    Assert-Equal $r.Status 200 "状态码"
    $body = Get-Json $r
    Assert-True ($body.cleaning_report.kept_rows -gt 0) "kept_rows 应该大于 0"
    Assert-Equal $body.cleaning_report.kept_rows $health.valid_sales_rows "清洗后保留行数"
    Assert-True ($body.data_period.start) "data_period.start 不能为空"
}

Check "响应头带安全策略" {
    Assert-True ($probe.Headers["X-Content-Type-Options"] -eq "nosniff") "缺 X-Content-Type-Options: nosniff"
    Assert-True ($probe.Headers["Cache-Control"] -eq "no-store") "缺 Cache-Control: no-store（经营数字不该被缓存）"
}

# ---------------------------------------------------------------------------
# 2. 指标接口
# ---------------------------------------------------------------------------

Write-Host ""
Write-Host "[2/6] 指标接口（/api/metrics/*）" -ForegroundColor Cyan

Check "GET /api/metrics/summary 正常区间返回累计口径" {
    $r = Invoke-Api -Path "/api/metrics/summary?start=2026-08-01&end=2026-08-31"
    Assert-Equal $r.Status 200 "状态码"
    $body = Get-Json $r
    Assert-True ($null -ne $body.net_revenue) "缺 net_revenue"
    Assert-True ([double]$body.net_revenue -gt 0) "net_revenue 应该大于 0"
    Assert-True ([int]$body.orders -gt 0) "orders 应该大于 0"
    Assert-Equal $body.start "2026-08-01" "回显的 start"
}

Check "GET /api/metrics/summary 日期格式非法返回 400" {
    $r = Invoke-Api -Path "/api/metrics/summary?start=2026-13-01&end=2026-08-31"
    Assert-Equal $r.Status 400 "状态码"
    Assert-True ($r.Text -like "*YYYY-MM-DD*") "错误信息应提示日期格式"
}

Check "GET /api/metrics/summary 缺少必填参数返回 422" {
    $r = Invoke-Api -Path "/api/metrics/summary?start=2026-08-01"
    Assert-Equal $r.Status 422 "状态码"
}

Check "GET /api/metrics/daily 按天返回，条数等于天数" {
    $r = Invoke-Api -Path "/api/metrics/daily?start=2026-08-01&end=2026-08-03"
    Assert-Equal $r.Status 200 "状态码"
    $body = Get-Json $r
    Assert-Equal $body.days.Count 3 "天数"
}

Check "GET /api/metrics/daily 超长区间返回 400（不把内存撑爆）" {
    $r = Invoke-Api -Path "/api/metrics/daily?start=1900-01-01&end=2100-12-31"
    Assert-Equal $r.Status 400 "状态码"
    Assert-True ($r.Text -like "*最长*") "错误信息应提示区间上限"
}

Check "GET /api/metrics/daily 带 store_id 过滤能收窄结果" {
    $all = Get-Json (Invoke-Api -Path "/api/metrics/summary?start=2026-08-01&end=2026-08-31")
    $one = Get-Json (Invoke-Api -Path "/api/metrics/summary?start=2026-08-01&end=2026-08-31&store_id=S02")
    Assert-True ([double]$one.net_revenue -lt [double]$all.net_revenue) "单店净营业额应小于全部门店"
    Assert-Equal $one.store_id "S02" "回显的 store_id"
}

# ---------------------------------------------------------------------------
# 3. 检索
# ---------------------------------------------------------------------------

Write-Host ""
Write-Host "[3/6] 检索（/api/retrieve）" -ForegroundColor Cyan

Check "POST /api/retrieve 片段够时恰好给 top_k 条" {
    $r = Invoke-Api -Method POST -Path "/api/retrieve" -Body @{ query = "退款政策"; top_k = 3 }
    Assert-Equal $r.Status 200 "状态码"
    $body = Get-Json $r
    Assert-Equal $body.results.Count 3 "返回条数"
    Assert-True ($body.results[0].doc_id) "结果缺 doc_id"
    Assert-True ($body.results[0].text) "结果缺 text"
}

Check "POST /api/retrieve top_k 超过片段总数时封顶而不是报错" {
    $r = Invoke-Api -Method POST -Path "/api/retrieve" -Body @{ query = "退款政策"; top_k = 99999 }
    Assert-Equal $r.Status 200 "状态码"
    $body = Get-Json $r
    Assert-True ($body.results.Count -le $totalChunks) "返回条数不应超过索引片段总数"
    Assert-True ($body.results.Count -gt 3) "封顶后应给出多于 3 条"
}

Check "POST /api/retrieve top_k=0 被参数校验拦下（422）" {
    $r = Invoke-Api -Method POST -Path "/api/retrieve" -Body @{ query = "退款政策"; top_k = 0 }
    Assert-Equal $r.Status 422 "状态码"
}

Check "POST /api/retrieve 无关问题时分数不高于相关问法" {
    $hit = Get-Json (Invoke-Api -Method POST -Path "/api/retrieve" -Body @{ query = "退款政策是什么"; top_k = 1 })
    $miss = Get-Json (Invoke-Api -Method POST -Path "/api/retrieve" -Body @{ query = "今天股市怎么样"; top_k = 1 })
    Assert-True ([double]$hit.results[0].score -ge [double]$miss.results[0].score) "相关问法的检索分数应不低于无关问法"
}

# ---------------------------------------------------------------------------
# 4. 问答与链路
# ---------------------------------------------------------------------------

Write-Host ""
Write-Host "[4/6] 问答（/api/chat）与链路（/api/trace）" -ForegroundColor Cyan

$dataAnswer = $null

Check "POST /api/chat 数据题走 SQL 口径，answer_type=data" {
    $r = Invoke-Api -Method POST -Path "/api/chat" -Body @{ question = "8月销售额最高的门店是哪家" }
    Assert-Equal $r.Status 200 "状态码"
    $script:dataAnswer = Get-Json $r
    Assert-Equal $script:dataAnswer.answer_type "data" "answer_type"
    Assert-True ($script:dataAnswer.answer -like "*S0*") "答案里应出现门店编号"
    Assert-True ($script:dataAnswer.trace_id) "缺 trace_id"
}

Check "POST /api/chat 文档题返回 citations" {
    $r = Invoke-Api -Method POST -Path "/api/chat" -Body @{ question = "退款行的金额是怎么规定的" }
    Assert-Equal $r.Status 200 "状态码"
    $body = Get-Json $r
    Assert-Equal $body.answer_type "doc" "answer_type"
    Assert-True ($body.citations.Count -gt 0) "文档题应带引用"
}

Check "POST /api/chat 知识库没覆盖时拒答，不编造" {
    $r = Invoke-Api -Method POST -Path "/api/chat" -Body @{ question = "文档里规定的生效时间是什么？" }
    Assert-Equal $r.Status 200 "契约要求无论如何 200"
    $body = Get-Json $r
    Assert-Equal $body.answer_type "refusal" "answer_type"
}

Check "POST /api/chat 空问题也返回 200（clarify）" {
    $r = Invoke-Api -Method POST -Path "/api/chat" -Body @{ question = "" }
    Assert-Equal $r.Status 200 "状态码"
    $body = Get-Json $r
    Assert-Equal $body.answer_type "clarify" "answer_type"
}

Check "GET /api/trace/{id} 能取回刚生成的链路" {
    Assert-True ($null -ne $dataAnswer) "上一条数据题没跑通，跳过"
    $r = Invoke-Api -Path ("/api/trace/" + $dataAnswer.trace_id)
    Assert-Equal $r.Status 200 "状态码"
    $body = Get-Json $r
    Assert-Equal $body.trace_id $dataAnswer.trace_id "trace_id"
    Assert-True ($body.steps.Count -gt 0) "steps 不应为空"
}

Check "GET /api/trace/不存在的id 返回 404" {
    $r = Invoke-Api -Path "/api/trace/t-19700101-notexist"
    Assert-Equal $r.Status 404 "状态码"
    Assert-True ($r.Text -like "*没有这个 trace_id*") "错误信息应说明 trace 不存在"
}

# ---------------------------------------------------------------------------
# 5. 边界：请求体上限、未知路径
# ---------------------------------------------------------------------------

Write-Host ""
Write-Host "[5/6] 边界与防护" -ForegroundColor Cyan

Check "POST /api/chat 超大请求体被拒（413）" {
    # 默认上限 64 KB，这里塞 200 KB。
    $big = "x" * 200000
    $r = Invoke-Api -Method POST -Path "/api/chat" -Body @{ question = $big }
    Assert-Equal $r.Status 413 "状态码"
    Assert-True ($r.Text -like "*上限*") "错误信息应提示请求体上限"
}

Check "GET 未知路径返回 404，不泄漏内部结构" {
    $r = Invoke-Api -Path "/api/rag/query"
    Assert-Equal $r.Status 404 "状态码"
}

Check "POST 未知路径返回 404" {
    $r = Invoke-Api -Method POST -Path "/api/rag/query" -Body @{ question = "x" }
    Assert-Equal $r.Status 404 "状态码"
}

if ($script:Token) {
    Check "配置 Token 后不带 Token 的 /api/* 被拒（401）" {
        $r = Invoke-Api -Path "/api/data_quality" -NoAuth
        Assert-Equal $r.Status 401 "状态码"
        Assert-True ($r.Headers["WWW-Authenticate"] -like "*Bearer*") "应带 WWW-Authenticate: Bearer"
    }

    Check "配置 Token 后错误 Token 同样被拒（401）" {
        $r = Invoke-Api -Path "/api/data_quality" -Headers @{ Authorization = "Bearer wrong-token" }
        Assert-Equal $r.Status 401 "状态码"
    }

    Check "GET /api/health 不要求 Token（留给探针）" {
        $r = Invoke-Api -Path "/api/health" -NoAuth
        Assert-Equal $r.Status 200 "状态码"
    }
} else {
    Write-Host "  跳过鉴权用例（未提供 -Token，服务端应当没设 KBQA_API_TOKEN）" -ForegroundColor DarkGray
}

# ---------------------------------------------------------------------------
# 6. 汇总
# ---------------------------------------------------------------------------

Write-Host ""
Write-Host "[6/6] 汇总" -ForegroundColor Cyan
Write-Host ""
Write-Host ("  PASS " + $script:Pass + "   FAIL " + $script:Fail) -ForegroundColor Cyan
Write-Host ""

if ($health.llm_mode -ne "live") {
    Write-Host "  提示：当前是 mock 降级模式（没配 LLM_API_KEY），答案由规则拼接，不代表线上效果。" -ForegroundColor DarkYellow
    Write-Host ""
}

if ($script:Fail -gt 0) { exit 1 }
exit 0
