# Try POST /api/leads/capture against a running backend. Works in Windows PowerShell 5.1.
#
#   cd <project root>
#   powershell -ExecutionPolicy Bypass -File scripts\test_lead_capture.ps1
#
# The agent key is read from backend\.env (AGENT_API_KEY); it is never printed.
# Each run uses new random emails and phone numbers, so it can be repeated. It saves
# real rows in whichever database the backend is using (demo data, safe to remove).

param(
    [string]$BaseUrl = "http://127.0.0.1:8000",
    [string]$EnvFile = "backend\.env"
)

$ErrorActionPreference = "Stop"
$Url = "$BaseUrl/api/leads/capture"

$line = Get-Content $EnvFile | Where-Object { $_ -like "AGENT_API_KEY=*" } | Select-Object -First 1
if (-not $line) { throw "AGENT_API_KEY is not set in $EnvFile" }
$AgentKey = $line.Split("=", 2)[1].Trim()

function Send-Lead([hashtable]$Body, [string]$Key = $AgentKey) {
    $bytes = [Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 5))
    $headers = @{}
    if ($Key) { $headers["X-Agent-API-Key"] = $Key }
    try {
        $r = Invoke-WebRequest -Method Post -Uri $Url -Headers $headers `
            -ContentType "application/json; charset=utf-8" -Body $bytes -UseBasicParsing
        $status = [int]$r.StatusCode; $text = $r.Content
    } catch {
        $resp = $_.Exception.Response
        if (-not $resp) { throw }
        $status = [int]$resp.StatusCode
        # Windows PowerShell 5.1 keeps the error body in ErrorDetails.
        $text = $_.ErrorDetails.Message
        if (-not $text) { $text = (New-Object IO.StreamReader($resp.GetResponseStream())).ReadToEnd() }
    }
    [pscustomobject]@{ Status = $status; Body = ($text | ConvertFrom-Json) }
}

function Show([string]$Title, $Result) {
    Write-Host ""
    Write-Host "== $Title" -ForegroundColor Cyan
    Write-Host ("HTTP " + $Result.Status)
    $Result.Body | ConvertTo-Json -Depth 5 -Compress | Write-Host
}

$run = Get-Random -Maximum 99999
function NewPhone { "+9477" + (Get-Random -Minimum 1000000 -Maximum 9999999) }

$email = "demo.$run@example.com"
$phone = NewPhone

# 1. A new customer asks for a demo.
$first = Send-Lead @{
    full_name = "Nimal Perera"; email = $email; phone = $phone; company_name = "Perera Hotels"
    preferred_language = "si"; contact_consent = $true
    interested_service = "ai_voice_agents"; demo_requested = $true
    enquiry_notes = "Wants a reservation agent for a boutique hotel."
}
Show "1. New customer (expect 201, demo_requested)" $first

# 2. The same person, a different enquiry, found by email alone.
Show "2. Returning customer by email (expect 201, same customer_id, new lead_id)" (Send-Lead @{
    full_name = "Nimal Perera"; email = $email; preferred_language = "si"; contact_consent = $true
    follow_up_requested = $true; enquiry_notes = "Second question about pricing."
})

# 3. The same person found by phone, written differently (local format).
$local = "0" + $phone.Substring(3)
Show "3. Returning customer by phone, local format $local (expect same customer_id)" (Send-Lead @{
    full_name = "Nimal Perera"; phone = $local; preferred_language = "en"; contact_consent = $true
})

# 4. A repeat of the same request with one idempotency key creates only one lead.
$key = [guid]::NewGuid().ToString()
$once = Send-Lead @{ full_name = "Kamal Silva"; email = "kamal.$run@example.com"; preferred_language = "en"
    contact_consent = $true; idempotency_key = $key }
$twice = Send-Lead @{ full_name = "Kamal Silva"; email = "kamal.$run@example.com"; preferred_language = "en"
    contact_consent = $true; idempotency_key = $key }
Show "4a. Idempotency key, first send (expect 201)" $once
Show "4b. Idempotency key, sent again (expect 200, same lead_id)" $twice

# 5. An email from one customer and a phone from another is a conflict.
$otherPhone = NewPhone
$other = Send-Lead @{ full_name = "Sunil Fernando"; email = "sunil.$run@example.com"; phone = $otherPhone
    preferred_language = "ta"; contact_consent = $true }
Show "5a. Conflict: email of Nimal + phone of Sunil (expect 409, nothing changed)" (Send-Lead @{
    full_name = "Someone"; email = $email; phone = $otherPhone; preferred_language = "en"; contact_consent = $true
})
Show "5b. Same request with contact_choice = phone (expect 201, Sunil's customer_id)" (Send-Lead @{
    full_name = "Someone"; email = $email; phone = $otherPhone; preferred_language = "en"
    contact_consent = $true; contact_choice = "phone"
})

# 6. Tamil name.
Show "6. Tamil name (expect 201)" (Send-Lead @{
    full_name = "நிமல் பெரேரா"; email = "tamil.$run@example.com"; preferred_language = "ta"; contact_consent = $true
})

# 7. Things that must be refused.
Show "7a. No email and no phone (expect 422)" (Send-Lead @{
    full_name = "No Contact"; preferred_language = "en"; contact_consent = $true })
Show "7b. Invalid email (expect 422)" (Send-Lead @{
    full_name = "Bad Email"; email = "not-an-email"; preferred_language = "en"; contact_consent = $true })
Show "7c. Invalid phone (expect 422)" (Send-Lead @{
    full_name = "Bad Phone"; phone = "call me"; preferred_language = "en"; contact_consent = $true })
Show "7d. Consent declined (expect 422, nothing stored)" (Send-Lead @{
    full_name = "No Consent"; email = "noconsent.$run@example.com"; preferred_language = "en"; contact_consent = $false })
Show "7e. Wrong API key (expect 401)" (Send-Lead @{
    full_name = "Intruder"; email = "intruder.$run@example.com"; preferred_language = "en"; contact_consent = $true
} "wrong-key-wrong-key-wrong-key")
Show "7f. No API key (expect 401)" (Send-Lead @{
    full_name = "Intruder"; email = "intruder2.$run@example.com"; preferred_language = "en"; contact_consent = $true
} "")
