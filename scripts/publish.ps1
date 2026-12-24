$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$remote=git remote get-url --push origin
if($remote -ne 'https://github.com/zhouhaozzz/FEA_Auto.git'){throw 'Check the origin URL before publishing.'}
if((git branch --show-current) -ne 'studio-v2'){throw 'Expected studio-v2.'}
git -c credential.helper= -c credential.helper=manager push --dry-run origin HEAD:refs/heads/studio-v2
if($LASTEXITCODE -ne 0){throw 'GitHub login is required. Use git credential-manager github login --browser.'}
git -c credential.helper= -c credential.helper=manager push --set-upstream origin HEAD:refs/heads/studio-v2
exit $LASTEXITCODE
