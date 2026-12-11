#!/usr/bin/env python3
"""Builds data/wrapped-2026.json: how the year's numbers are spread across every tracked player, so a player's "2026 Wrapped" on
aoe2autoscout.com can say "top 2% of tracked players". Read-only apart from that one output file.

For each player (every file under data/pro, data/pc, data/console and data/streamer) it counts the games played in YEAR across all ladders
and takes: games, hours played, win rate (players with 100+ games) and the longest win streak. Players with fewer than 10 games that year are
left out (the Wrapped needs at least 10). Each metric is written as 101 cut-offs: the value at the 0th, 1st ... 100th percentile."""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

YEAR = "2026"
MIN_GAMES = 10
MIN_FOR_WIN_RATE = 100
GROUPS = ("pro", "pc", "console", "streamer")


def cutoffs(values):
    vals = sorted(values)
    if not vals:
        return []
    n = len(vals)
    return [vals[min(n - 1, int(round(p / 100 * (n - 1))))] for p in range(101)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(__file__).parent / "data"), help="the data folder")
    ap.add_argument("--groups", default=",".join(GROUPS))
    ap.add_argument("--out", default=None, help="output file (default: <root>/wrapped-YEAR.json)")
    a = ap.parse_args()
    root = Path(a.root)
    games, hours, rates, streaks = [], [], [], []
    seen = 0
    for group in a.groups.split(","):
        for path in sorted((root / group).glob("*.json")):
            try:
                p = json.loads(path.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"skip {path.name}: {e}", file=sys.stderr)
                continue
            ms = []
            for lad in (p.get("ladders") or {}).values():
                for m in lad.get("matches") or []:
                    if m.get("won") is not None and str(m.get("date") or "")[:4] == YEAR:
                        ms.append(m)
            seen += 1
            if len(ms) < MIN_GAMES:
                continue
            ms.sort(key=lambda m: (str(m.get("startedAt") or m.get("date") or ""), m.get("matchId") or 0))
            wins = sum(1 for m in ms if m["won"])
            run = best = 0
            for m in ms:
                run = run + 1 if m["won"] else 0
                best = max(best, run)
            games.append(len(ms))
            hours.append(sum((m.get("dur") or 0) for m in ms) / 3600)
            streaks.append(best)
            if len(ms) >= MIN_FOR_WIN_RATE:
                rates.append(wins / len(ms))
    out = {
        "year": int(YEAR),
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "players": len(games),
        "playersChecked": seen,
        "winRatePlayers": len(rates),
        "metrics": {"games": cutoffs(games), "hours": [round(x, 2) for x in cutoffs(hours)], "winRate": [round(x, 4) for x in cutoffs(rates)], "bestStreak": cutoffs(streaks)},
    }
    (Path(a.out) if a.out else root / f"wrapped-{YEAR}.json").write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    print(f"wrote data/wrapped-{YEAR}.json: {len(games)} players with {MIN_GAMES}+ games in {YEAR} (of {seen} checked); {len(rates)} with {MIN_FOR_WIN_RATE}+ for win rate")


if __name__ == "__main__":
    main()
