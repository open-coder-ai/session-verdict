# Wait for sv-style tests to complete and then run main branch tests

$repoRoot = "C:\Users\jothi\Work\OpenCode\GITHUB\session-verdict"
$pluginDir = "$repoRoot\plugins\session-verdict"
$svStyleOutput = "$pluginDir\sv_style_shard0_durations.txt"
$mainOutput = "$pluginDir\main_shard0_durations.txt"

function Test-Completion($file) {
    if (-not (Test-Path $file)) { return $false }
    $content = Get-Content $file
    $matches = $content | Select-String -Pattern "(passed|failed).*in \d+\.\d+s"
    return $matches.Count -gt 0
}

Write-Output "[$(Get-Date)] Waiting for sv-style tests to complete..."
$timeout = [datetime]::Now.AddMinutes(180)
while ([datetime]::Now -lt $timeout) {
    if (Test-Completion $svStyleOutput) {
        Write-Output "[$(Get-Date)] OK: sv-style tests completed!"
        break
    }
    Start-Sleep -Seconds 60
}

Write-Output "[$(Get-Date)] Checking out main branch..."
Push-Location $repoRoot
git checkout main
Pop-Location

Write-Output "[$(Get-Date)] Running test shard 0 on main branch..."
Push-Location $pluginDir

Write-Output "[$(Get-Date)] Getting shard 0 test files for main..."
$testFilesOutput = python tools/test_shard.py 0 2 ubuntu-latest

Write-Output "[$(Get-Date)] Running pytest with durations on main..."
python -m pytest --durations=30 $testFilesOutput 2>&1 | Tee-Object -FilePath $mainOutput

Pop-Location

Write-Output "[$(Get-Date)] Comparing results..."
python compare_durations.py $svStyleOutput $mainOutput | Tee-Object -FilePath "$pluginDir\comparison_report.txt"
Write-Output "[$(Get-Date)] OK: All done! Results saved to comparison_report.txt"
