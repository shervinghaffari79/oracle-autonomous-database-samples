<#
.SYNOPSIS
  Launch Qwen3.5-9B + Ask Oracle Select AI APEX-style UI on Windows Server (Port 5000 on Local LAN IP).

.DESCRIPTION
  Auto-detects NVIDIA T4 (16 GB) vs L4 (24 GB+), configures and starts Ollama with qwen3.5:9b,
  warms the model into GPU VRAM, and launches openai_auth_proxy.py (with the Ask Oracle APEX UI,
  MovieStream sample DB, 50-chunk RAG index, ReAct Agent, and all 9 chart types) bound to
  0.0.0.0:5000 so any machine on your network can reach http://<LOCAL_SERVER_IP>:5000/.

.EXAMPLE
  .\start_windows_server.ps1
  .\start_windows_server.ps1 -Port 5000 -ApiKey "sk-local-my-secret-key" -OpenFirewall
  .\start_windows_server.ps1 -BindHost "192.168.1.50" -Port 5000
#>

param(
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 5000,
    [string]$Model = "qwen3.5:9b",
    [string]$ApiKey = $env:API_KEY,
    [ValidateSet("off", "on")]
    [string]$ThinkingMode = "off",
    [switch]$OpenFirewall
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

# 1. Verify prerequisites (Python 3 & Ollama)
$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PythonCmd) { $PythonCmd = Get-Command python3 -ErrorAction SilentlyContinue }
if (-not $PythonCmd) {
    Write-Error "Python 3 not found on PATH. Install Python 3.10+ from https://www.python.org/downloads/windows/"
}

$OllamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $OllamaCmd) {
    Write-Error "Ollama not found on PATH. Install Ollama for Windows from https://ollama.com/download/windows"
}

# 2. Detect GPU (T4 16 GB vs L4 24 GB+)
$GpuName = "Unknown GPU"
$GpuVramMb = 0
$OllamaCtx = 8192
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $GpuLine = (nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits | Select-Object -First 1)
    if ($GpuLine) {
        $Parts = $GpuLine.Split(",")
        $GpuName = $Parts[0].Trim()
        $GpuVramMb = [int]($Parts[1].Trim())
        if ($GpuVramMb -ge 22000) {
            $OllamaCtx = 32768
        } else {
            $OllamaCtx = 8192
        }
    }
}
Write-Host "[gpu] Detected: $GpuName ($GpuVramMb MiB) -> OLLAMA_CONTEXT_LENGTH=$OllamaCtx" -ForegroundColor Cyan

# 3. Generate Bearer API key if not provided
if ([string]::IsNullOrWhiteSpace($ApiKey)) {
    $ApiKey = & $PythonCmd.Source -c "import secrets; print('sk-local-' + secrets.token_urlsafe(24))"
}

# 4. Detect local LAN IPv4 address for display
$LocalIp = $BindHost
if ($BindHost -eq "0.0.0.0") {
    $DetectedIp = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notlike "127.*" -and
            $_.IPAddress -notlike "169.254.*" -and
            $_.PrefixOrigin -ne "WellKnown"
        } |
        Sort-Object InterfaceMetric |
        Select-Object -First 1 -ExpandProperty IPAddress
    if ($DetectedIp) { $LocalIp = $DetectedIp } else { $LocalIp = "127.0.0.1" }
}

# 5. Optional Windows Firewall rule for inbound TCP port 5000
if ($OpenFirewall) {
    $RuleName = "Ask Oracle Select AI Local LLM (TCP $Port)"
    $Existing = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
    if (-not $Existing) {
        Write-Host "[firewall] Adding inbound TCP rule for port $Port (requires Administrator)..." -ForegroundColor Yellow
        New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow | Out-Null
    } else {
        Write-Host "[firewall] Rule '$RuleName' already exists." -ForegroundColor Green
    }
}

# 6. Configure and start Ollama on loopback 127.0.0.1:11434 (never exposed directly without auth)
$env:OLLAMA_HOST = "127.0.0.1:11434"
$env:OLLAMA_CONTEXT_LENGTH = "$OllamaCtx"
$env:OLLAMA_NUM_PARALLEL = "1"
$env:OLLAMA_FLASH_ATTENTION = "1"
$env:OLLAMA_KV_CACHE_TYPE = "q8_0"
$env:OLLAMA_KEEP_ALIVE = "-1"

$OllamaReady = $false
try {
    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
    $OllamaReady = $true
    Write-Host "[ollama] Existing Ollama service detected on 127.0.0.1:11434." -ForegroundColor Green
} catch {
    Write-Host "[ollama] Starting Ollama server on 127.0.0.1:11434..." -ForegroundColor Cyan
    Start-Process -FilePath $OllamaCmd.Source -ArgumentList "serve" -WindowStyle Hidden
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
            $OllamaReady = $true
            break
        } catch {}
    }
}

if (-not $OllamaReady) {
    Write-Error "Ollama failed to start on 127.0.0.1:11434."
}

Write-Host "[ollama] Pulling model $Model (skipped automatically if already cached)..." -ForegroundColor Cyan
& $OllamaCmd.Source pull $Model

Write-Host "[ollama] Warming up $Model into GPU VRAM..." -ForegroundColor Cyan
$WarmBody = @{
    model      = $Model
    messages   = @(@{ role = "user"; content = "OK" })
    max_tokens = 4
    think      = $false
    stream     = $false
} | ConvertTo-Json -Depth 5
Invoke-RestMethod -Uri "http://127.0.0.1:11434/v1/chat/completions" `
    -Method Post -ContentType "application/json" -Body $WarmBody -TimeoutSec 180 | Out-Null

# 7. Launch Authenticated OpenAI Proxy + Ask Oracle APEX UI on BindHost:Port
$env:UPSTREAM_URL = "http://127.0.0.1:11434"
$env:UPSTREAM_BACKEND = "ollama"
$env:API_KEY = $ApiKey
$env:PROXY_HOST = $BindHost
$env:PROXY_PORT = "$Port"
$env:DEFAULT_MODEL = $Model
$env:THINKING_MODE = $ThinkingMode

Write-Host ""
Write-Host "========================================================================" -ForegroundColor Green
Write-Host " Ask Oracle Select AI + Qwen3.5-9B Server Starting on Windows Server" -ForegroundColor Green
Write-Host "========================================================================" -ForegroundColor Green
Write-Host " GPU:             $GpuName ($GpuVramMb MiB) | Context: $OllamaCtx"
Write-Host " Model:           $Model | Thinking: $ThinkingMode"
Write-Host " Bind Address:    ${BindHost}:${Port}"
Write-Host " Ask Oracle UI:   http://${LocalIp}:${Port}/"
Write-Host " Health Check:    http://${LocalIp}:${Port}/health"
Write-Host " OpenAI API Base: http://${LocalIp}:${Port}/v1"
Write-Host " Login Username:  askoracleadmin"
Write-Host " Bearer API Key:  $ApiKey"
Write-Host "------------------------------------------------------------------------"
Write-Host " If unreachable from other LAN hosts, run in an Admin PowerShell:"
Write-Host "   New-NetFirewallRule -DisplayName 'Ask Oracle Select AI (Port $Port)' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow"
Write-Host "========================================================================" -ForegroundColor Green
Write-Host ""

& $PythonCmd.Source (Join-Path $ScriptDir "openai_auth_proxy.py")
