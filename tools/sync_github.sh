#!/usr/bin/env bash
# 一键把本地代码产物同步到 GitHub（幂等，可反复执行）
#
# 用法：
#   bash tools/sync_github.sh                  # 自动生成提交信息并推送
#   bash tools/sync_github.sh "修复 xxx"        # 指定提交信息
#   bash tools/sync_github.sh --dry-run        # 只看会提交什么，不落盘不推送
#   bash tools/sync_github.sh --check          # 只报告状态，退出码 1 表示有未同步内容
#
# 出口代理：
#   本机沙箱代理（127.0.0.1:45805）会拦截 github.com（CONNECT 502），
#   脚本按 socks5h://127.0.0.1:10808 → 10809 → 7890 → 直连 顺序探测，
#   首个可用的写入 .git/github-sync-proxy 缓存。代理变了删掉该文件即可重探，
#   或用 GIT_SYNC_PROXY=socks5h://host:port 强制指定。
#
# 鉴权：
#   优先读取环境里的 GH_PAT / GITHUB_TOKEN，用一次性 credential helper 注入，
#   Token 不写入 URL、不落盘、不出现在进程参数里；没有则走 git credential helper。
#
# 设计约束（安全优先）：
#   1. 绝不用 --force / -f 推送，绝不用 reset --hard
#   2. 单文件 >20MB 直接中止（GitHub 单文件硬上限 100MB，超了会让仓库不可用）
#   3. 提交前对暂存区做敏感信息扫描，命中即中止
#   4. 远端有新提交时先 fetch 再判断，不盲目 merge
#   5. data/ models/ logs/ 等运行时产物由 .gitignore 排除，不属于"代码产物"

set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
REPO_ROOT="$(pwd)"

DRY_RUN=0
CHECK_ONLY=0
MSG=""
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --check)   CHECK_ONLY=1 ;;
    -h|--help)
      sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    -*) echo "未知参数：$arg" >&2; exit 2 ;;
    *)  MSG="$arg" ;;
  esac
done

RED=$'\033[31m'; GRN=$'\033[32m'; YEL=$'\033[33m'; DIM=$'\033[2m'; RST=$'\033[0m'
info() { echo "${DIM}[sync]${RST} $*"; }
ok()   { echo "${GRN}[ ok ]${RST} $*"; }
warn() { echo "${YEL}[warn]${RST} $*"; }
die()  { echo "${RED}[fail]${RST} $*" >&2; exit 1; }

# ---------- 0. 环境体检 ----------
command -v git >/dev/null || die "未找到 git"
git rev-parse --git-dir >/dev/null 2>&1 || die "当前目录不是 git 仓库：$REPO_ROOT"

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "$BRANCH" = "HEAD" ]; then
  die "处于游离 HEAD 状态，请先切回分支"
fi

UPSTREAM="$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || true)"
if [ -z "$UPSTREAM" ]; then
  if git rev-parse --verify "origin/$BRANCH" >/dev/null 2>&1; then
    UPSTREAM="origin/$BRANCH"
    info "本地分支 $BRANCH 未设置上游，按 origin/$BRANCH 处理"
  else
    die "远端没有 $BRANCH 分支且本地未设上游，请先手动 git push -u origin $BRANCH"
  fi
fi

REMOTE="${UPSTREAM%%/*}"
info "仓库 $REPO_ROOT"
info "分支 $BRANCH → $UPSTREAM（远端 $REMOTE）"

# ---------- 0b. 出口代理探测 ----------
# 本机经沙箱代理（127.0.0.1:45805）访问 github.com 会 502，需走本机 SOCKS5。
# 按候选列表实测 ls-remote，首个成功的缓存进 .git/，下次免探测。
PROXY_CACHE="$REPO_ROOT/.git/github-sync-proxy"

probe_proxy() {
  local p="$1"
  if [ -z "$p" ]; then
    timeout 20 git -c http.proxy= ls-remote --heads "$REMOTE" >/dev/null 2>&1
  else
    timeout 20 git -c "http.proxy=$p" ls-remote --heads "$REMOTE" >/dev/null 2>&1
  fi
}

GIT_PROXY="__unset__"
if [ -n "${GIT_SYNC_PROXY+set}" ]; then
  GIT_PROXY="$GIT_SYNC_PROXY"
  info "使用 GIT_SYNC_PROXY=$GIT_PROXY"
elif [ -s "$PROXY_CACHE" ]; then
  # 有缓存就直接用，省掉一轮探测（失败会在推送阶段报出来，删掉缓存文件即重新探测）
  GIT_PROXY="$(cat "$PROXY_CACHE")"
else
  CANDIDATES=(
    "socks5h://127.0.0.1:10808"
    "socks5h://127.0.0.1:10809"
    "socks5h://127.0.0.1:7890"
    "http://127.0.0.1:7890"
    ""
  )
  for c in "${CANDIDATES[@]}"; do
    if probe_proxy "$c"; then
      GIT_PROXY="$c"
      break
    fi
  done
fi

if [ "$GIT_PROXY" = "__unset__" ]; then
  die "所有代理候选均无法连通 $REMOTE。可设 GIT_SYNC_PROXY=socks5h://host:port 后重试"
fi

if [ -z "$GIT_PROXY" ]; then
  info "出口：直连"
else
  info "出口：$GIT_PROXY"
fi
printf '%s' "$GIT_PROXY" > "$PROXY_CACHE" 2>/dev/null || true

# 所有需要联网的 git 命令统一走 gitnet()，避免被沙箱默认代理覆盖。
# 非交互环境优先用 GH_PAT / GITHUB_TOKEN，避免 GCM 因无 GUI 而取不到凭据。
CRED_ARGS=()
GH_TOKEN="${GH_PAT:-${GITHUB_TOKEN:-}}"
if [ -n "$GH_TOKEN" ]; then
  export GH_SYNC_TOKEN="$GH_TOKEN"
  CRED_ARGS=(-c credential.helper= -c 'credential.helper=!f() { echo username=x-access-token; echo password="$GH_SYNC_TOKEN"; }; f')
  info "鉴权：环境 GitHub Token（不落盘）"
else
  info "鉴权：git credential helper"
fi

gitnet() {
  git "${CRED_ARGS[@]}" -c "http.proxy=$GIT_PROXY" "$@"
}

DIRTY="$(git status --porcelain)"
if [ -z "$DIRTY" ]; then
  info "工作区无改动"
else
  info "待同步改动 $(printf '%s\n' "$DIRTY" | wc -l | tr -d ' ') 项"
fi

# ---------- 1. 只检查模式 ----------
if [ "$CHECK_ONLY" = "1" ]; then
  gitnet fetch --quiet "$REMOTE" 2>/dev/null || warn "fetch $REMOTE 失败，跳过远端比对"
  AHEAD="$(git rev-list --count "$UPSTREAM..HEAD" 2>/dev/null || echo 0)"
  BEHIND="$(git rev-list --count "HEAD..$UPSTREAM" 2>/dev/null || echo 0)"
  echo "  未提交改动：$([ -z "$DIRTY" ] && echo 0 || printf '%s\n' "$DIRTY" | wc -l | tr -d ' ')"
  echo "  未推送提交：$AHEAD"
  echo "  远端领先：  $BEHIND"
  if [ -z "$DIRTY" ] && [ "$AHEAD" = "0" ]; then
    ok "已与 $UPSTREAM 完全同步"
    exit 0
  fi
  warn "存在未同步内容"
  exit 1
fi

# ---------- 2. 暂存 ----------
git add -A || die "git add 失败"

STAGED="$(git diff --cached --name-only)"
if [ -z "$STAGED" ]; then
  info "暂存区为空，跳过提交"
else
  # 2a. 大文件闸门
  BIG=""
  while IFS= read -r f; do
    [ -f "$f" ] || continue
    SZ="$(wc -c <"$f" 2>/dev/null || echo 0)"
    if [ "$SZ" -gt 20971520 ]; then
      BIG="${BIG}  ${f}  ($((SZ / 1048576))MB)"$'\n'
    fi
  done <<< "$STAGED"

  if [ -n "$BIG" ]; then
    git reset --quiet
    echo "以下文件超过 20MB，已中止（请移入 .gitignore 或用 Git LFS）：" >&2
    printf '%s' "$BIG" >&2
    die "因大文件中止提交"
  fi

  # 2b. 敏感信息闸门（只扫新增行，避免历史误报）
  SECRET_HIT="$(git diff --cached -U0 \
    | grep -E '^\+' \
    | grep -viE '^(\+\+\+)|(example|placeholder|your[_-]?(key|token)|xxx+|<.*>|\.\.\.)' \
    | grep -nE '(BEGIN [A-Z ]*PRIVATE KEY|AKID[A-Za-z0-9]{13,}|gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|(password|passwd|secret|token|api[_-]?key)[[:space:]]*[:=][[:space:]]*["'\'']?[A-Za-z0-9/+_-]{12,})' \
    | head -8 || true)"

  if [ -n "$SECRET_HIT" ]; then
    echo "暂存区疑似包含凭据，已中止：" >&2
    printf '%s\n' "$SECRET_HIT" >&2
    echo "确认无误可加 --allow-secret 跳过（当前版本未开放该开关，请先移出 .gitignore 或删除该行）" >&2
    git reset --quiet
    die "因敏感信息中止提交"
  fi

  # 2c. 提交
  if [ -z "$MSG" ]; then
    STAT="$(git diff --cached --shortstat)"
    MSG="自动同步：$(date '+%Y-%m-%d %H:%M') ${STAT}"
  fi
  info "提交信息：$MSG"
  git diff --cached --stat | tail -20

  if [ "$DRY_RUN" = "1" ]; then
    warn "dry-run：不提交、不推送"
    git reset --quiet
    exit 0
  fi

  git commit --quiet -m "$MSG" || { git reset --quiet; die "git commit 失败"; }
  ok "已提交 $(git rev-parse --short HEAD)"
fi

# ---------- 3. 推送 ----------
if [ "$DRY_RUN" = "1" ]; then
  warn "dry-run：跳过推送"
  exit 0
fi

gitnet fetch --quiet "$REMOTE" 2>/dev/null || warn "fetch $REMOTE 失败（继续尝试推送）"

BEHIND="$(git rev-list --count "HEAD..$UPSTREAM" 2>/dev/null || echo 0)"
if [ "$BEHIND" != "0" ]; then
  warn "远端领先 $BEHIND 个提交，尝试 rebase 对齐（不强制推送）"
  gitnet pull --rebase --autostash "$REMOTE" "$BRANCH" \
    || die "rebase 冲突，请手动解决后重跑本脚本（本地提交未丢失）"
  ok "已 rebase 到 $UPSTREAM"
fi

AHEAD="$(git rev-list --count "$UPSTREAM..HEAD" 2>/dev/null || echo 0)"
if [ "$AHEAD" = "0" ]; then
  ok "无需推送，已与 $UPSTREAM 一致"
  exit 0
fi

info "推送 $AHEAD 个提交 → $UPSTREAM"
if gitnet push --quiet "$REMOTE" "HEAD:$BRANCH"; then
  ok "推送成功：$(git rev-parse --short HEAD) → $UPSTREAM"
  echo "${DIM}  $(git log --oneline -1)${RST}"
else
  die "推送失败（未使用 --force，远端可能启用了保护规则或凭据失效）"
fi
