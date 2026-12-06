param([Parameter(Mandatory=$true)][string]$SdkBin)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot
$out=Join-Path $root 'runtime/desktop'
New-Item -ItemType Directory -Force $out | Out-Null
foreach($file in 'Microsoft.Web.WebView2.Core.dll','Microsoft.Web.WebView2.WinForms.dll','WebView2Loader.dll'){
    Copy-Item -LiteralPath (Join-Path $SdkBin $file) -Destination $out -Force
}
& "$env:WINDIR/Microsoft.NET/Framework64/v4.0.30319/csc.exe" /nologo /target:library /platform:x64 "/out:$out\FgoDesktop.dll" "/reference:$out\Microsoft.Web.WebView2.Core.dll" "/reference:$out\Microsoft.Web.WebView2.WinForms.dll" /reference:System.Windows.Forms.dll "$root\desktop\Window.cs"
if($LASTEXITCODE){exit $LASTEXITCODE}
