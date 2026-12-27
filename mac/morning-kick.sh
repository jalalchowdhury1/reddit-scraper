#!/bin/bash
# Daily Reader morning kick (28 Sep 2026). GitHub's own cron starts these jobs
# 2-4 h late. 07:00, 08:30 and 10:00 (com.jalal.daily-reader-kick): the Mac scrapes AM Reads
# only; AWS One Clock starts am_reads.yml + github_trending.yml at those times (27 Dec 2026:
# the Mac's own second start of both was dropped). The GitHub cron lines stay as a backup.
# Log line per job: "KICK OK <workflow>" or "KICK FAILED <workflow>".
export PATH=/opt/homebrew/bin:/usr/bin:/bin
REPO=jalalchowdhury1/reddit-scraper
# 19:00 + 01:00 slots (15 Dec 2026): GitHub's "every 6 h" Trending cron really fires 1-2 times a
# day, so 15:00Z -> next 12:00Z left the GitHub tab 21 h old (limit 18 h). Those slots kick Trending only.
case "$(date +%H)" in
  19|01) WFS="github_trending.yml" ;;
  *) WFS=""   # AWS One Clock starts both workflows at 07:00 / 08:30 / 10:00
     # AM Reads itself first, from the Mac (4 Nov 2026: Cloudflare walls GitHub's runners).
     # lockf: a manual run and a scheduled one never share the clone; the lock dies with the process.
     lockf -t 0 "$HOME/.local/share/am-reads.lock" /bin/bash "$HOME/.local/bin/am-reads-mac.sh" 2>&1 | tail -3 ;;
esac
for wf in $WFS; do
  ok=0
  for i in 1 2 3; do
    gh workflow run "$wf" -R "$REPO" && { ok=1; break; }
    sleep 30
  done
  [ "$ok" = 1 ] && echo "$(date '+%F %T') KICK OK $wf" || echo "$(date '+%F %T') KICK FAILED $wf"
done
