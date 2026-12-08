# Turn a Markdown document into a PDF: pandoc makes HTML, Edge prints it.
#
# Usage:
#   scripts\md_to_pdf.ps1 docs\phase_plans\phase_0.md
#   scripts\md_to_pdf.ps1 docs\plan.md -Output docs\pdf\Plan.pdf -Title "Plan"
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$Output = "",
    [string]$Title = ""
)

$ErrorActionPreference = "Stop"

$sourcePath = (Resolve-Path $Source).Path
if (-not $Output) { $Output = [IO.Path]::ChangeExtension($sourcePath, ".pdf") }
$outputPath = [IO.Path]::GetFullPath($Output)
if (-not $Title) { $Title = [IO.Path]::GetFileNameWithoutExtension($sourcePath) }

$edgePaths = @(
    "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
)
$edge = $edgePaths | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { throw "Microsoft Edge was not found." }
if (-not (Get-Command pandoc -ErrorAction SilentlyContinue)) { throw "pandoc was not found." }

$css = Join-Path $PSScriptRoot "md_to_pdf.css"
$workDir = Join-Path ([IO.Path]::GetTempPath()) ("md_to_pdf_" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $workDir | Out-Null
$html = Join-Path $workDir "document.html"

try {
    pandoc $sourcePath --from gfm --to html5 --standalone --embed-resources `
        --css $css --metadata "pagetitle=$Title" --output $html
    if ($LASTEXITCODE -ne 0) { throw "pandoc failed." }

    $htmlUri = ([Uri]$html).AbsoluteUri
    $edgeArgs = @(
        "--headless", "--disable-gpu", "--no-pdf-header-footer",
        "--user-data-dir=$workDir\profile",
        "--print-to-pdf=$outputPath", $htmlUri
    )
    Start-Process -FilePath $edge -ArgumentList $edgeArgs -Wait -WindowStyle Hidden
    if (-not (Test-Path $outputPath)) { throw "Edge did not write the PDF." }
    Write-Output "Wrote $outputPath"
}
finally {
    Remove-Item -Recurse -Force $workDir -ErrorAction SilentlyContinue
}
