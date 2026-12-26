# SSSM ビルド用エントリーポイント（初回環境準備・テストビルド・リリースビルド対応）
param(
    [switch]$Setup,
    [switch]$TestBuild,
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $ProjectRoot '.build/python312/python.exe'
$BuildScript = Join-Path $ProjectRoot 'scripts/build_release.py'

if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Build Python not found at $PythonExe. See BUILDING.md for setup instructions."
}

$BuildArgs = @('-X', 'utf8', $BuildScript)
if ($Setup) { $BuildArgs += '--setup' }
if ($TestBuild) { $BuildArgs += '--test-build' }
if ($SkipTests) { $BuildArgs += '--skip-tests' }

& $PythonExe @BuildArgs
exit $LASTEXITCODE
