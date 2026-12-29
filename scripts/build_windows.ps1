# Time Manager — Windows build script (Phase 9).
#
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
#
# Produces:
#   build\...             PyInstaller work files (safe to delete)
#   dist\TimeManager\     the portable app (TimeManager.exe + TimeManagerTray.exe)
#   dist\TimeManager-v<version>-windows-portable.zip
#
# Requirements: Python 3.12+ (`py` launcher) on Windows 10/11. No admin rights.

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "== Time Manager build ==" -ForegroundColor Cyan
# Per-phase timing, printed at the end. A build is a wall-clock experience for
# whoever is waiting on it, so the numbers that explain it belong in the log
# rather than in somebody's stopwatch.
$phaseTimings = [System.Collections.Generic.List[string]]::new()
$totalWatch = [System.Diagnostics.Stopwatch]::StartNew()
function Start-Phase([string]$name) {
    Write-Host "== $name ==" -ForegroundColor Cyan
    return [System.Diagnostics.Stopwatch]::StartNew()
}
function End-Phase([string]$name, $watch) {
    $watch.Stop()
    $script:phaseTimings.Add(("{0}: {1:n1}s" -f $name, $watch.Elapsed.TotalSeconds))
}

# 1. Fresh build venv ---------------------------------------------------------
if (Test-Path ".build-venv") { Remove-Item -Recurse -Force ".build-venv" }
py -3.12 -m venv .build-venv
if ($LASTEXITCODE -ne 0) { py -3 -m venv .build-venv }
.\.build-venv\Scripts\python -m pip install --upgrade pip
# The dev file adds pytest: the gate below runs the suite from this venv.
.\.build-venv\Scripts\python -m pip install -r requirements-dev.txt -r requirements-build.txt

# 2. Test-suite gate: never ship a red build ----------------------------------
$phase = Start-Phase "Running the test suite"
# `-ra --tb=short` is for this log, not for the developer: when the suite dies
# on the build machine, the log is the only evidence, and a bare `-q` run that
# is killed leaves no summary at all (that is how the 1.8.25 gate failed: 20
# minutes of dots, then nothing). The exit code is printed for the same reason.
# Parallel workers: the suite is ~1200 tests in independent files, and the
# build was spending twenty minutes of every release waiting for them one at a
# time. `--dist loadfile` keeps each file whole in one worker, because a file's
# tests share a module-level QApplication and a database.
.\.build-venv\Scripts\python -m pytest -q -ra --tb=short -n auto --dist loadfile
$testExit = $LASTEXITCODE
End-Phase "tests" $phase
if ($testExit -ne 0) {
    Write-Host "pytest exit code: $testExit" -ForegroundColor Red
    throw "Tests failed - aborting the build."
}

# 3. Bundle --------------------------------------------------------------------
$phase = Start-Phase "PyInstaller"
& ".\.build-venv\Scripts\python.exe" -m PyInstaller time-manager.spec --noconfirm
$buildExit = $LASTEXITCODE
End-Phase "PyInstaller" $phase
if ($buildExit -ne 0) { throw "PyInstaller failed." }

# 4. Frozen smoke checks -------------------------------------------------------
# Serial by necessity: these run the frozen exe itself, one after another, and
# each one is a separate process against the same build. Nothing here can be
# parallelised without running two copies of the app at once.
$phase = Start-Phase "Smoke checks on the frozen build"
$exe = ".\dist\TimeManager\TimeManager.exe"
& $exe --version
& $exe --show-extension-path
& $exe --init-db --db "$env:TEMP\tm-smoke.db"
& $exe --status --db "$env:TEMP\tm-smoke.db"
# The study reader needs PySide6.QtPdf, which is imported lazily, so a bundle
# missing it looks healthy until someone opens a session. This fails the build
# instead: it caught a 1.1.0 build that shipped without QtPdf.
& $exe --reader-selftest
if ($LASTEXITCODE -ne 0) { throw "The frozen build cannot open the study reader (see above)." }
# The bundled typefaces are copied in by the spec, so a packaging change can
# drop them and the font row would silently fall back. This fails the build
# instead: it checks each family's files and licence, and that Qt registers it.
& $exe --font-selftest
if ($LASTEXITCODE -ne 0) { throw "The frozen build cannot load the bundled typefaces (see above)." }
# The rule rows show each app's own icon, extracted with the Windows shell icon
# provider. On this machine that is verifiable and on any other it is not, which
# is exactly why the frozen Windows build checks it: two real executables must
# give two different icons, and both must cache and read back. A skip here is a
# failure, because on Windows there is nothing to skip.
# The Start menu shortcut is written through IShellLink by ctypes, which cannot
# be exercised from Linux, so the frozen build proves it here: it writes and
# removes a real .lnk in a throwaway folder. A skip on Windows is a failure.
$shortcutOutput = & $exe --shortcut-selftest 2>&1
$shortcutOutput | Write-Host
if ($LASTEXITCODE -ne 0 -or ($shortcutOutput -join "`n") -match "skipped") {
    throw "The frozen build cannot write a Start menu shortcut (see above)."
}
$iconOutput = & $exe --icon-selftest 2>&1
$iconOutput | Write-Host
if ($LASTEXITCODE -ne 0 -or ($iconOutput -join "`n") -match "skipped") {
    throw "The frozen build cannot read a real executable icon (see above)."
}
End-Phase "smoke checks" $phase
Remove-Item "$env:TEMP\tm-smoke.db*" -ErrorAction SilentlyContinue

# 5. Portable zip ----------------------------------------------------------------
$version = & .\.build-venv\Scripts\python -c "from app import __version__; print(__version__)"
New-Item -ItemType Directory -Force -Path "build" | Out-Null
Set-Content -Path "build\version.ini" -Value "[app]`nversion=$version"   # read by installer\time-manager.iss
# 5b. A no-console launcher next to the exes: starts the (always working)
# console exe with its window hidden. Lifesaver when some antivirus blocks
# the windowed TimeManagerTray.exe but leaves the console one alone.
Copy-Item "scripts\Start Time Manager.vbs" "dist\TimeManager\" -Force

$zip = "dist\TimeManager-v$version-windows-portable.zip"
Compress-Archive -Path "dist\TimeManager\*" -DestinationPath $zip -Force


# 6. Remove PyInstaller's scratch folder -------------------------------
# Its half-wired exes ("Failed to load Python DLL" when run) have twice
# been mistaken for the finished app on a real machine, so on a developer's
# machine it goes as soon as the build is done. On CI it stays: the workflow
# caches it, and PyInstaller's analysis of the stdlib and of PySide6 is the
# slowest part of freezing. Nobody runs an exe out of a runner's build folder.
if (-not $env:CI) {
    Remove-Item -Recurse -Force "build\time-manager" -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "Build OK:" -ForegroundColor Green
Write-Host "  dist\TimeManager\TimeManagerTray.exe    <- run THIS one"
Write-Host "  $zip"
Write-Host '  (the build\ folder is PyInstaller scratch - never run exes from there)'
Write-Host ""
Write-Host "Next steps for users: docs\PACKAGING.md (install / update / extension)."

$totalWatch.Stop()
Write-Host ""
Write-Host "== Build timings ==" -ForegroundColor Cyan
foreach ($line in $phaseTimings) { Write-Host "  $line" }
Write-Host ("  total: {0:n1}s" -f $totalWatch.Elapsed.TotalSeconds)
