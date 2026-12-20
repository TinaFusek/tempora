# Starts TEMPORA in one step: project environment first, then the database, then the app.
# Run from PowerShell:  .\start.ps1
Set-Location $PSScriptRoot
& .\.venv\Scripts\Activate.ps1
# Docker needs the Neo4j password; it lives in secrets.json (never in a committed file)
$secrets = Get-Content .\secrets.json -Raw | ConvertFrom-Json
if (-not $secrets.NEO4J_PASSWORD) { Write-Error "Add NEO4J_PASSWORD to secrets.json"; exit 1 }
$env:NEO4J_PASSWORD = $secrets.NEO4J_PASSWORD
docker compose up -d
streamlit run temporal_law/chat_app.py
