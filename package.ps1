# Build a Windows x64 portable archive with a pinned Python embeddable runtime.
$ErrorActionPreference = 'Stop'
$version = '3.0.0-preview.11'
$pythonVersion = '3.13.17'
$pythonSha = '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
$bundle = "ArkPatch-v$version-win-x64"
$build = Join-Path $PSScriptRoot 'build'
$dist = Join-Path $PSScriptRoot 'dist'
$work = Join-Path $build ([guid]::NewGuid().ToString('N'))
$stage = Join-Path $work 'ArkPatch'
$runtime = Join-Path $stage 'runtime'
$backend = Join-Path $stage 'v2'
$pythonZip = "python-$pythonVersion-embed-amd64.zip"
$download = Join-Path $build $pythonZip
$zip = Join-Path $dist "$bundle.zip"
$verify = Join-Path $work '解压验证 Test'
New-Item -Path $backend,$dist -ItemType Directory -Force | Out-Null
try {
    if (!(Test-Path -LiteralPath $download)) {
        Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/$pythonVersion/$pythonZip" -OutFile $download
    }
    if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $pythonSha) { throw 'Python archive checksum mismatch' }
    Expand-Archive -LiteralPath $download -DestinationPath $runtime
    # The isolated interpreter only loads its standard library and the shipped modules.
    Set-Content -LiteralPath (Join-Path $runtime 'python313._pth') -Encoding ascii -Value @('python313.zip','.','..\v2')
    & (Join-Path $PSScriptRoot 'v2\src\build.ps1')
    foreach ($file in 'ArkPatch.exe','使用说明.txt','CHANGELOG.md') {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $stage
    }
    foreach ($name in 'acf_state','apply_start','bridge','events','layout','offline_engine','preflight','project','repair','same_build','settings','steam_blocks','steam_manifest','verify_build','version_index') {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot "v2\$name.py") -Destination $backend
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $artifact = Join-Path $work "$bundle.zip"
    [IO.Compression.ZipFile]::CreateFromDirectory($stage,$artifact,[IO.Compression.CompressionLevel]::Optimal,$true,[Text.Encoding]::UTF8)
    Expand-Archive -LiteralPath $artifact -DestinationPath $verify
    $app = Join-Path $verify 'ArkPatch'
    $exe = Join-Path $app 'ArkPatch.exe'
    $python = Join-Path $app 'runtime\python.exe'
    $smoke = Start-Process -FilePath $exe -ArgumentList '--check-portable' -WorkingDirectory $verify -WindowStyle Hidden -PassThru -Wait
    if ($smoke.ExitCode -ne 0) { throw "Portable launcher check failed ($($smoke.ExitCode))" }
    # Tests need to import each other. Add them only to the extracted test copy.
    foreach ($file in 'test_offline.py','test_v2.py','test_version_index.py','test_compatibility.py','test_incidents.py','test_repair.py','test_same_build.py','test_resilience.py','test_retries.py','test_universal.py') {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot "v2\$file") -Destination (Join-Path $app 'v2')
        & $python -E -s -B -X utf8 (Join-Path $app "v2\$file")
        if ($LASTEXITCODE -ne 0) { throw "Test failed: $file" }
    }
    Copy-Item -LiteralPath $artifact -Destination $zip -Force
    $digest = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath (Join-Path $dist 'SHA256SUMS.txt') -Value "$digest  $bundle.zip" -Encoding ascii
    Write-Output "Verified $zip ($digest)"
} finally {
    if (Test-Path -LiteralPath $work) {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}
