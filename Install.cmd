@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "BSCHEK_API_TOKEN="
set "GH_TOKEN="
set "GITHUB_TOKEN="
pushd "%~dp0" || exit /b 1
set "BSCHEK_OPTION=%~1"
set "BSCHEK_EXTRA=%~2"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -Command ^
  "$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue';" ^
  "$dir = $null; $status = 1; $options = @();" ^
  "try {" ^
  "  if ($env:BSCHEK_EXTRA -or ($env:BSCHEK_OPTION -and $env:BSCHEK_OPTION -cnotin @('--check','--update','--uninstall','--profile'))) {" ^
  "    throw 'Use one option only: --check, --update, --uninstall or --profile.';" ^
  "  };" ^
  "  if ($env:BSCHEK_OPTION) { $options += $env:BSCHEK_OPTION };" ^
  "  if (!(Test-Path -LiteralPath '.\bootstrap.py' -PathType Leaf)) { throw 'Extract the entire archive before installing.' };" ^
  "  $uv = (Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source;" ^
  "  if (!$uv) {" ^
  "    $local = Join-Path $HOME '.local\bin\uv.exe';" ^
  "    if (Test-Path -LiteralPath $local -PathType Leaf) { $uv = $local };" ^
  "  };" ^
  "  if (!$uv) {" ^
  "    $arch = $env:PROCESSOR_ARCHITEW6432; if (!$arch) { $arch = $env:PROCESSOR_ARCHITECTURE };" ^
  "    switch ($arch) {" ^
  "      'ARM64' { $target = 'aarch64'; $expected = '59e6d919bed1f72035e622a7c930058f08a8931c4c78ceaf9f56e7fb74dd2c48' }" ^
  "      'AMD64' { $target = 'x86_64'; $expected = '529e78a9cec6cd7e3e014f7ecd8bda0c113969d4ed0f2efeedb85c30943325b8' }" ^
  "      default { throw 'Install uv for your platform and try again.' }" ^
  "    };" ^
  "    $path = Join-Path ([IO.Path]::GetTempPath()) ('bschek-' + [guid]::NewGuid().ToString('N'));" ^
  "    $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User;" ^
  "    $acl = [Security.AccessControl.DirectorySecurity]::new();" ^
  "    $acl.SetAccessRuleProtection($true,$false);" ^
  "    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($owner,'FullControl','ContainerInherit, ObjectInherit','None','Allow'));" ^
  "    $dir = [IO.Directory]::CreateDirectory($path,$acl).FullName;" ^
  "    $zip = Join-Path $dir 'uv.zip';" ^
  "    $url = 'https://github.com/astral-sh/uv/releases/download/0.13.8/uv-' + $target + '-pc-windows-msvc.zip';" ^
  "    Write-Host 'Downloading uv 0.13.8...';" ^
  "    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12;" ^
  "    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip;" ^
  "    if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) { throw 'SHA-256 mismatch for uv.zip.' };" ^
  "    Expand-Archive -LiteralPath $zip -DestinationPath $dir;" ^
  "    $uv = (Get-ChildItem -LiteralPath $dir -File -Recurse -Filter uv.exe | Select-Object -First 1).FullName;" ^
  "    if (!$uv) { throw 'Missing uv.exe in archive.' };" ^
  "  };" ^
  "  $env:BSCHEK_UV = $uv;" ^
  "  & $uv run --no-project --python 3.13 --no-config --managed-python python -IB bootstrap.py @options;" ^
  "  $status = $LASTEXITCODE;" ^
  "} catch { [Console]::Error.WriteLine($_.Exception.Message) } finally {" ^
  "  if ($dir) { Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction Continue };" ^
  "  if (!$env:BSCHEK_OPTION -and ![Console]::IsInputRedirected -and ![Console]::IsOutputRedirected) { [void](Read-Host 'Press Enter to close') };" ^
  "}; exit $status"
set "BSCHEK_STATUS=%ERRORLEVEL%"
popd
exit /b %BSCHEK_STATUS%
