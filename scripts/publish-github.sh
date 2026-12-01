#!/usr/bin/env bash
set -euo pipefail
owner="${1:?Usage: bash scripts/publish-github.sh YOUR_OTHER_GITHUB_USERNAME}"
name="${2:-tg-ads-expiry-mini}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
command -v git >/dev/null || { echo 'Install git first' >&2; exit 1; }
command -v gh >/dev/null || { echo 'Install GitHub CLI first' >&2; exit 1; }
active="$(gh api user --jq .login)"
if [[ "$active" != "$owner" || "$active" == 'Byusdt' ]]; then
  echo "STOP: active account '$active' is not permitted owner '$owner' (and must not be Byusdt)." >&2
  exit 1
fi
[[ ! -d .git ]] || { echo 'STOP: use freshly extracted source with no .git directory' >&2; exit 1; }
for f in .env data backups; do [[ ! -e "$f" ]] || { echo "STOP: private path '$f' present" >&2; exit 1; }; done
repo="$owner/$name"
echo "Publishing v1.0.8 to https://github.com/$repo (PUBLIC)"
user_id="$(gh api user --jq .id)"
gh auth setup-git
git init -b main
git config --local user.name "$owner"
git config --local user.email "${user_id}+${owner}@users.noreply.github.com"
git add -A
if git diff --cached --name-only | grep -Ei '(^|/)(\.env$|data/|backups/)|\.(sqlite|sqlite3|db)(-|$)|\.pem$|\.key$'; then
  echo 'STOP: secret/database staged' >&2; exit 1
fi
git commit -m 'release: TG Ads Expiry Mini v1.0.8 public source'
gh repo create "$repo" --public --source . --remote origin --push
git tag v1.0.8
git push origin v1.0.8
gh release create v1.0.8 --repo "$repo" --title 'v1.0.8 (beta)' --prerelease --generate-notes
echo "SUCCESS: https://github.com/$repo"
echo "RELEASE: https://github.com/$repo/releases/tag/v1.0.8"
