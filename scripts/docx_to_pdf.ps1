# Convierte un .docx a PDF con Microsoft Word (debe estar instalado).
# Uso: powershell -ExecutionPolicy Bypass -File scripts/docx_to_pdf.ps1 <entrada.docx> [salida.pdf]
param(
    [Parameter(Mandatory = $true)][string]$InputPath,
    [string]$OutputPath
)

$in = (Resolve-Path $InputPath).Path
if (-not $OutputPath) { $OutputPath = [System.IO.Path]::ChangeExtension($in, ".pdf") }
$out = [System.IO.Path]::GetFullPath($OutputPath)

$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
try {
    $doc = $word.Documents.Open($in, $false, $true)
    $doc.ExportAsFixedFormat($out, 17)   # 17 = wdExportFormatPDF
    $doc.Close($false)
    Write-Output "Generado: $out"
}
finally {
    $word.Quit()
    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($word) | Out-Null
}
