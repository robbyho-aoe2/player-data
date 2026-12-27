#!/usr/bin/env python3
"""Builds data/year-recaps/console-<year>.json: the weekly console recap's numbers, for a whole calendar year.

The counting rules are the weekly ones (weekly_extras.py, rivalries.py, weekly_customs.py). Three things are better than a
week-sized report could be, because the AoE2Companion rating history gives every player's real Elo at any date:
  - Elo change and Biggest Movers compare the rating going into the year with the rating now.
  - Biggest Upsets use both players' ratings at the time of the game, not their ratings today.
  - Placement games never show up in either (the history starts at a player's 10th game).

The file is kept out of data/weekly-reports/ and its index.json, which the weekly routine and tests chain week to week.

Usage:
    python3 build_year_recap.py [--year 2026] [--data-dir data/console] [--out data/year-recaps/console-2026.json]
"""
import argparse
import bisect
import glob
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import rivalries as rv
import weekly_customs as wc
import weekly_extras as wx

API = "https://data.aoe2companion.com/api"
UA = {"User-Agent": "AoE2DataPipeline/1.0"}
LADDERS = {"1v1 Console": "rm_1v1_console", "Team Console": "rm_team_console"}
NEW_PLAYER_ROWS = 300
MOVER_MIN_GAMES = 20


def get_json(url, retries=6):
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            wait = 10 * (attempt + 1) if e.code in (403, 429) else 3 * (attempt + 1)
        except Exception:
            wait = 3 * (attempt + 1)
        time.sleep(wait)
    return None


def stamp(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def load(data_dir):
    """Every console player, keeping only the two console ladders (the PC games are most of the weight and none of the recap)."""
    players = []
    for fn in glob.glob(f"{data_dir}/*.json"):
        with open(fn, encoding="utf-8") as f:
            p = json.load(f)
        ladders = {}
        for name in LADDERS:
            lad = (p.get("ladders") or {}).get(name) or {}
            for m in lad.get("matches") or []:
                m.pop("patch", None)
            ladders[name] = {"meta": lad.get("meta") or {}, "matches": lad.get("matches") or []}
        players.append({"name": p.get("name"), "profileId": p.get("profileId"), "ladders": ladders})
    return players


def rating_history(pid):
    """{ladder: [(time, gamesPlayed, ratingAfter, change), ...] oldest first}, or None if the API gave nothing."""
    d = get_json(f"{API}/profiles/{pid}/ratings?language=en")
    if not d:
        return None
    out = {}
    for name, lb in LADDERS.items():
        rows = []
        for block in d.get("ratings") or []:
            if block.get("leaderboardId") != lb:
                continue
            for e in block.get("ratings") or []:
                if e.get("rating") is not None and e.get("date"):
                    rows.append((stamp(e["date"]), e.get("games") or 0, e["rating"], e.get("ratingDiff")))
        rows.sort()
        out[name] = rows
    return out


def fetch_histories(ids, workers):
    hist, done, lock = {}, [0], threading.Lock()

    def one(pid):
        h = rating_history(pid)
        with lock:
            if h is not None:
                hist[pid] = h
            done[0] += 1
            if done[0] % 250 == 0:
                print(f"  rating histories {done[0]}/{len(ids)} ({done[0] - len(hist)} failed)", flush=True)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, ids))
    return hist


def match_rating(match_id, pid):
    """The player's rating going into one match, from the match itself (only needed when a history is cut short)."""
    d = get_json(f"{API}/matches/{match_id}?language=en")
    for t in (d or {}).get("teams") or []:
        for p in t.get("players") or []:
            if p.get("profileId") == pid:
                return p.get("rating")
    return None


def start_and_now(player, history, year_start, year_start_date):
    """Per ladder: (rating going into the year, rating now). Either can be None."""
    out = {}
    for name in LADDERS:
        rows = (history or {}).get(name) or []
        now = rows[-1][2] if rows else player["ladders"][name]["meta"].get("latestRating")
        start = None
        before = [r for r in rows if r[0] < year_start]
        if before:
            start = before[-1][2]
        elif rows:
            if rows[0][1] <= 11:  # first rated during the year: measure from the end of placements
                start = rows[0][2]
            else:  # history cut short inside the year: ask the first game of the year what they were rated
                games = sorted((m for m in player["ladders"][name]["matches"] if (m.get("date") or "") >= year_start_date and m.get("startedAt")),
                               key=lambda m: m["startedAt"])
                if games:
                    start = match_rating(games[0]["matchId"], player["profileId"])
        out[name] = (start, now)
    return out


def rating_going_in(rows, times, match):
    """Rating before this match, read off the history entry the match produced."""
    if not rows or not match.get("startedAt") or match.get("won") is None:
        return None
    begin = stamp(match["startedAt"])
    i = bisect.bisect_right(times, begin + 30)
    if i >= len(rows):
        return None
    when, _, after, change = rows[i]
    if change is None or when > begin + 2 * (match.get("dur") or 0) + 1800 or (change > 0) != bool(match["won"]):
        return None
    return after - change


def upsets(players, history, start, end, top=5, min_duration=300):
    by_id = {p["profileId"]: p for p in players}
    times = {pid: [r[0] for r in (h.get("1v1 Console") or [])] for pid, h in history.items()}
    seen, found = set(), []
    for p in players:
        pid = p["profileId"]
        for m in p["ladders"]["1v1 Console"]["matches"]:
            opps = m.get("opponents") or []
            mid = m.get("matchId")
            if not wx.in_window(m.get("date"), start, end) or wx.is_void_match(m) or len(opps) != 1 or mid in seen:
                continue
            if (m.get("dur") or 0) < min_duration:
                continue
            oid = opps[0].get("profileId")
            if pid not in history or oid not in history or oid not in by_id:
                continue
            seen.add(mid)
            mine = rating_going_in(history[pid].get("1v1 Console"), times[pid], m)
            theirs = rating_going_in(history[oid].get("1v1 Console"), times[oid], dict(m, won=not m["won"]))
            if mine is None or theirs is None:
                continue
            win_id, win_r, lose_id, lose_r = (pid, mine, oid, theirs) if m["won"] else (oid, theirs, pid, mine)
            if win_r >= lose_r:
                continue
            found.append({"winnerId": win_id, "winnerName": by_id[win_id]["name"], "winnerRating": win_r,
                          "loserId": lose_id, "loserName": by_id[lose_id]["name"], "loserRating": lose_r,
                          "gap": lose_r - win_r, "map": m.get("map"), "date": m.get("date"), "matchId": mid,
                          "durSeconds": m.get("dur")})
    found.sort(key=lambda r: -r["gap"])
    print(f"  upsets: {len(seen)} 1v1 games checked, {len(found)} won by the lower-rated player")
    return found[:top]


def movers(players, ratings, start, end, year_start_date, top=10):
    recent = (datetime.fromisoformat(year_start_date) - timedelta(days=365)).date().isoformat()   # anyone who played the year before
    late = (datetime.fromisoformat(end) - timedelta(days=90)).date().isoformat()
    rows, now_board, start_board = [], [], []
    for p in players:
        pid = p["profileId"]
        s, n = ratings[pid]["1v1 Console"]
        matches = p["ladders"]["1v1 Console"]["matches"]
        games = sum(1 for m in matches if wx.in_window(m.get("date"), start, end) and not wx.is_void_match(m))
        if s is not None and n is not None and games >= MOVER_MIN_GAMES:
            rows.append({"name": p["name"], "profileId": pid, "delta": n - s, "ratingNow": n})
        if n is not None and any((m.get("date") or "") > late for m in matches):
            now_board.append((n, pid, p["name"]))
        if s is not None and any(recent < (m.get("date") or "") < year_start_date for m in matches):
            start_board.append((s, pid))
    rows.sort(key=lambda r: -r["delta"])
    was_top = {pid for _, pid in sorted(start_board, reverse=True)[:20]}
    new_top = [{"name": name, "profileId": pid, "ratingNow": r} for r, pid, name in sorted(now_board, reverse=True)[:20] if pid not in was_top]
    return {"gainers": [r for r in rows if r["delta"] > 0][:top],
            "losers": [r for r in rows[::-1] if r["delta"] < 0][:top],
            "newTop20": new_top}


def debut_players(players, ratings, year_start_date, end):
    """Players whose first console game of any kind is inside the year."""
    out = []
    for p in players:
        games = [m for name in LADDERS for m in p["ladders"][name]["matches"] if m.get("date")]
        if not games or min(m["date"] for m in games) < year_start_date:
            continue
        games = [m for m in games if m["date"] <= end]
        if len(games) < 10:
            continue
        games.sort(key=lambda m: (m.get("startedAt") or m["date"], m.get("matchId") or 0))
        first = games[:10]
        results = [m["won"] for m in first if m.get("won") is not None]
        r = ratings[p["profileId"]]
        rating = r["1v1 Console"][1] if r["1v1 Console"][1] is not None else r["Team Console"][1]
        out.append({"name": p["name"], "profileId": p["profileId"], "totalGames": len(games), "rating": rating,
                    "firstTenWinRate": round(sum(1 for w in results if w) / len(results), 4) if results else None,
                    "daySpan": (datetime.fromisoformat(first[-1]["date"]) - datetime.fromisoformat(first[0]["date"])).days})
    out.sort(key=lambda r: (-r["totalGames"], r["name"] or ""))
    return out


def rivalry_rows(data_dir, names, start, end, top=10):
    """The pairs who met most in the year, each with its all-time and in-year record."""
    pairs = rv.load_console_pairs(data_dir)
    rows = []
    for (a, b), matches in pairs.items():
        inside = [m for m in matches if wx.in_window(m["date"], start, end) and m["selfWon"] is not None]
        if len(inside) < 5 or a not in names or b not in names:
            continue
        decided = [m for m in matches if m["selfWon"] is not None and m["date"] and m["date"] <= end]

        def score(ms):
            wins = sum(1 for m in ms if (m["selfId"] if m["selfWon"] else m["oppId"]) == a)
            return f"{wins}-{len(ms) - wins}"

        rows.append({"nameA": names[a], "idA": a, "nameB": names[b], "idB": b, "allTimeGames": len(decided), "record": score(decided),
                     "gamesThisWeek": len(inside), "recordThisWeek": score(inside)})
    rows.sort(key=lambda r: (-r["gamesThisWeek"], -r["allTimeGames"]))
    return rows[:top]


def rivalry_of_year(rows):
    """The busiest pair that was also close: at least a third of its games went to the weaker side."""
    for r in rows:
        x, y = map(int, r["recordThisWeek"].split("-"))
        if min(x, y) * 3 >= x + y:
            return {"nameA": r["nameA"], "idA": r["idA"], "nameB": r["nameB"], "idB": r["idB"], "gamesThisWindow": r["gamesThisWeek"],
                    "record": r["recordThisWeek"], "allTimeGames": r["allTimeGames"], "allTimeRecord": r["record"]}
    return None


def customs(ids, start, end, top=5):
    """weekly_customs.py's collection and counting, with 100 games a page so a whole year is a few thousand requests at most."""
    ordered, matches = sorted(ids), {}
    for i in range(0, len(ordered), wc.CHUNK):
        chunk = ordered[i:i + wc.CHUNK]
        page = 1
        while page <= 3000:
            url = f"{API}/matches?" + urllib.parse.urlencode({"profile_ids": ",".join(map(str, chunk)), "leaderboard_ids": "unranked",
                                                             "page": page, "per_page": 100})
            d = get_json(url)
            if d is None:
                raise SystemExit(f"custom games: no answer for chunk {i // wc.CHUNK + 1}, page {page}")
            rows = d.get("matches") or []
            if not rows:
                break
            for m in rows:
                if wc.in_window(m.get("started"), start, end):
                    matches[m["matchId"]] = m
            if min((m.get("started") or "")[:10] for m in rows) <= start:
                break
            page += 1
            time.sleep(0.2)
        print(f"  custom games: chunk {i // wc.CHUNK + 1}/{-(-len(ordered) // wc.CHUNK)}, {page} pages, {len(matches)} games so far", flush=True)
    per, kept = wc.tally(matches, set(ids))
    ranked = sorted(per.items(), key=lambda kv: (-kv[1]["games"], -kv[1]["wins"], kv[1]["name"] or ""))[:top]
    return {"mostCustoms": [{"name": r["name"], "profileId": pid, "games": r["games"], "wins": r["wins"], "losses": r["losses"],
                             "record": f'{r["wins"]}-{r["losses"]}'} for pid, r in ranked],
            "totalCustomGames": kept, "playersWithCustoms": len(per)}


def civ_debuts(players, start, end, prior_start, prior_end):
    now, before = defaultdict(lambda: defaultdict(int)), set()
    total = 0
    for p in players:
        for name in LADDERS:
            key = "1v1" if name == "1v1 Console" else "Team"
            for m in p["ladders"][name]["matches"]:
                civ = m.get("civ")
                if not civ or wx.is_void_match(m):
                    continue
                if wx.in_window(m.get("date"), prior_start, prior_end):
                    before.add(civ)
                elif wx.in_window(m.get("date"), start, end):
                    total += 1
                    c = now[civ]
                    c["games" + key] += 1
                    c["wins" + key] += 1 if m["won"] else 0
    rows = []
    for civ, c in now.items():
        if civ in before:
            continue
        games, wins = c["games1v1"] + c["gamesTeam"], c["wins1v1"] + c["winsTeam"]
        rows.append({"civ": civ, "games": games, "pickRate": round(games / total, 4), "winRate": round(wins / games, 4),
                     "games1v1": c["games1v1"], "winRate1v1": round(c["wins1v1"] / c["games1v1"], 4) if c["games1v1"] else None,
                     "gamesTeam": c["gamesTeam"], "winRateTeam": round(c["winsTeam"] / c["gamesTeam"], 4) if c["gamesTeam"] else None})
    rows.sort(key=lambda r: -r["games"])
    return rows


def game_totals(players, start, end):
    by_size = wx.compute_game_breakdown(players, start, end)
    totals = wx.compute_alltime_and_growth(players, end, start)
    totals.update({"windowCombined": by_size["total"], "window1v1": totals["growth1v1"], "windowTeam": totals["growthTeam"],
                   "windowBySize": by_size, "lowActivityCaveat": False})
    return totals


def recount(players, out_path, start, end, first_day):
    with open(out_path, encoding="utf-8") as f:
        report = json.load(f)
    end = report["windowEnd"]
    old_totals, old_new = report["totalGames"], report["biggestMovers"]["newTop20"]
    report["totalGames"] = game_totals(players, start, end)
    # ratings at both ends are already in the player index: now, and now minus the year's change
    ratings = {}
    for p in players:
        row = report["playerIndex"].get(str(p["profileId"])) or {}
        now, change = row.get("elo1v1"), row.get("elo1v1Change")
        ratings[p["profileId"]] = {"1v1 Console": (now - change if now is not None and change is not None else None, now)}
    report["biggestMovers"]["newTop20"] = movers(players, ratings, start, end, first_day)["newTop20"]
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, separators=(",", ":"))
    print("game counts before:", old_totals["windowBySize"], "after:", report["totalGames"]["windowBySize"])
    print("new to the top 20 before:", [p["name"] for p in old_new])
    print("new to the top 20 after:", [p["name"] for p in report["biggestMovers"]["newTop20"]])
    lone = [(m["date"], m["matchId"]) for p in players for m in p["ladders"]["Team Console"]["matches"]
            if wx.in_window(m.get("date"), start, end) and not m.get("teammates")]
    months = defaultdict(int)
    for d, _ in lone:
        months[d[:7]] += 1
    print(f"team records with no teammates: {len(lone)}, by month {dict(sorted(months.items()))}, latest {sorted(lone)[-5:]}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--data-dir", default="data/console")
    ap.add_argument("--out", default=None)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--no-customs", action="store_true", help="skip the custom-game pull (for a quick test)")
    ap.add_argument("--recount", action="store_true",
                    help="only redo the game counts and New to the top 20 in an existing report, from the player files (no API)")
    a = ap.parse_args()
    out_path = a.out or f"data/year-recaps/console-{a.year}.json"
    # half-open (start, end], the weekly convention: the last day of the year before is the excluded boundary
    start, prior_start = f"{a.year - 1}-12-31", f"{a.year - 2}-12-31"
    first_day = f"{a.year}-01-01"
    end = min(f"{a.year}-12-31", datetime.now(timezone.utc).date().isoformat())
    year_start = datetime(a.year, 1, 1, tzinfo=timezone.utc).timestamp()

    players = load(a.data_dir)
    print(f"{len(players)} console players loaded", flush=True)
    if not players:
        raise SystemExit("no player files")
    if a.recount:
        return recount(players, out_path, start, end, first_day)
    ids = {p["profileId"] for p in players}
    names = {p["profileId"]: p["name"] for p in players}
    active_ids = sorted(p["profileId"] for p in players
                        if any(wx.in_window(m.get("date"), start, end) for name in LADDERS for m in p["ladders"][name]["matches"]))
    print(f"{len(active_ids)} of them played in {a.year}; reading their rating histories", flush=True)
    history = fetch_histories(active_ids, a.workers)
    failed = len(active_ids) - len(history)
    if failed > len(active_ids) * 0.02:
        raise SystemExit(f"{failed} of {len(active_ids)} rating histories could not be read; not writing a report with holes in it")

    active = set(active_ids)
    ratings = {}
    for p in players:
        pid = p["profileId"]
        if pid in active:
            ratings[pid] = start_and_now(p, history.get(pid), year_start, first_day)
        else:
            latest = {name: p["ladders"][name]["meta"].get("latestRating") for name in LADDERS}
            ratings[pid] = {name: (latest[name], latest[name]) for name in LADDERS}
    snap_start = {str(pid): {"rating1v1": r["1v1 Console"][0], "ratingTeam": r["Team Console"][0]} for pid, r in ratings.items()}
    snap_end = {str(pid): {"rating1v1": r["1v1 Console"][1], "ratingTeam": r["Team Console"][1]} for pid, r in ratings.items()}

    totals = game_totals(players, start, end)
    civs = wx.compute_civ_popularity(players, start, end, prior_start, start, min_games=500)
    civs["newCivsDebut"] = civ_debuts(players, start, end, prior_start, start)
    rows = rivalry_rows(a.data_dir, names, start, end)
    debuts = debut_players(players, ratings, first_day, end)
    last_game = max(m["date"] for p in players for name in LADDERS for m in p["ladders"][name]["matches"]
                    if wx.in_window(m.get("date"), start, end))

    report = {
        "year": a.year,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "date": str(a.year),
        "windowStart": first_day,
        "windowEnd": last_game,
        "activePlayers": wx.compute_active_players(players, start, end),
        "totalGames": totals,
        "mostGames": wx.compute_most_games(players, start, end, snap_start, snap_end),
        "rivalries": rows,
        "rivalryOfWeek": rivalry_of_year(rows),
        "biggestUpsets": upsets(players, history, start, end),
        "newPlayers": debuts[:NEW_PLAYER_ROWS],
        "newPlayersTotal": len(debuts),
        "civPopularity": civs,
        "biggestMovers": movers(players, ratings, start, end, first_day),
        "moverMinGames": MOVER_MIN_GAMES,
        "topSquads": wx.compute_squads(players, start, end, top=5, roster_ids=ids),
        "playerIndex": wx.compute_player_index(players, start, end, snap_start, snap_end),
    }
    if not a.no_customs:
        report.update(customs(ids, start, end))
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, separators=(",", ":"))
    print(f"wrote {out_path}: {report['activePlayers']} active players, {totals['windowCombined']} games, "
          f"{len(debuts)} debuts, {failed} histories missing", flush=True)


if __name__ == "__main__":
    sys.exit(main())
