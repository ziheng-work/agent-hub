#!/bin/sh
# 重建全部软链（幂等）。克隆仓库后如果软链丢了，跑一次即可。
set -e
cd "$(dirname "$0")/.."

for f in CLAUDE.md AGENTS.md GEMINI.md; do
  ln -sfn shared/RULES.md "$f"
done

mkdir -p .claude .agents
ln -sfn ../shared/skills .claude/skills
ln -sfn ../shared/skills .agents/skills

ls -l CLAUDE.md AGENTS.md GEMINI.md .claude/skills .agents/skills
