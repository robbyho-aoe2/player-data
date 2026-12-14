"""Weekly Discord roundup: the biggest rating swings (listed gains first, drops last) and most-played members for the last 7 days.

Reads data/discord-roster.json (people, each with a main profile id plus known alts), pulls each account's
rating history and matches from aoe2companion, and writes data/discord-weekly.json for the Cloudflare worker
to turn into the Monday post. Rating moves come from the ratings endpoint (per ladder), games from matches.
"""
import json, sys, time, datetime, urllib.request, urllib.parse
API = "https://data.aoe2companion.com/api"
HDR = {"User-Agent": "AoE2DataPipeline/1.0 (github.com/robbyho-aoe2)"}
LADDER_LABEL = {"rm_1v1": "PC 1v1", "rm_team": "PC Team", "ew_1v1": "EW 1v1", "ew_team": "EW Team", "qp_rm_1v1": "Quick Play 1v1", "qp_rm_team": "Quick Play Team",
                "dm_1v1": "DM 1v1", "dm_team": "DM Team", "rm_1v1_console": "Console 1v1", "rm_team_console": "Console Team",
                "ew_1v1_console": "Console EW 1v1", "ew_team_console": "Console EW Team"}
MIN_LADDER_GAMES = 1      # a ladder needs at least this many games in the window to count as a move
TOP_MOVERS, TOP_GAMES = 15, 5

def get(path, tries=4):
    for i in range(tries):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(API + path, headers=HDR), timeout=40))
        except Exception as e:
            if i == tries - 1: raise
            time.sleep(2 + 2 * i)

def parse(ts):  # "2026-10-19T00:29:14.000Z"
    return datetime.datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)

def fetch_matches(pid, since):
    out, seen = [], set()
    for page in range(1, 8):
        d = get(f"/matches?profile_ids={pid}&per_page=100&page={page}&language=en")
        ms = d.get("matches", [])
        new = [m for m in ms if m["matchId"] not in seen]
        if not new: break
        for m in new: seen.add(m["matchId"])
        out += new
        if min(parse(m["started"]) for m in new) < since or len(ms) < 100: break
    return [m for m in out if parse(m["started"]) >= since]

def main(roster_path, out_path, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    since = now - datetime.timedelta(days=7)
    roster = json.load(open(roster_path, encoding="utf-8"))["people"]
    moves, games = [], []
    for person in roster:
        total, accts = 0, {}
        try:
            shown = get(f"/profiles/{person['ids'][0]}?language=en").get("name") or person["name"]      # the main account's AoE2 name, not the Discord name
        except Exception:
            shown = person["name"]
        for idx, pid in enumerate(person["ids"]):
            try:
                ms = fetch_matches(pid, since)
                rt = get(f"/profiles/{pid}/ratings?language=en")
            except Exception as e:
                print("skip", person["name"], pid, str(e)[:80], file=sys.stderr); continue
            total += len(ms)
            name = None
            for m in ms:
                for t in m.get("teams", []):
                    for p in t.get("players", []):
                        if p["profileId"] == pid: name = p.get("name") or name
            for lb in rt.get("ratings", []):
                if lb.get("leaderboardId") == "unranked": continue      # unranked games carry no Elo
                rows = [r for r in lb.get("ratings", []) if parse(r["date"]) >= since]
                if len(rows) < MIN_LADDER_GAMES: continue
                rows.sort(key=lambda r: r["date"])
                change = sum(r.get("ratingDiff") or 0 for r in rows)
                moves.append({"person": shown, "discord": person["name"], "profileId": pid, "account": name, "alt": idx > 0,
                              "ladder": LADDER_LABEL.get(lb.get("leaderboardId")) or lb.get("leaderboardName"), "ladderId": lb.get("leaderboardId"),
                              "change": change, "rating": rows[-1]["rating"], "games": len(rows)})
        games.append({"person": shown, "discord": person["name"], "games": total})
        time.sleep(0.2)
    # one line per person per ladder: a player can appear again if a different ladder also makes the list.
    # (A main and an alt on the same ladder count once, whichever moved more.)
    best = {}
    for m in moves:
        if m["change"] == 0: continue
        k = (m["person"], m["ladderId"])
        if k not in best or abs(m["change"]) > abs(best[k]["change"]): best[k] = m
    movers = sorted(best.values(), key=lambda m: -abs(m["change"]))[:TOP_MOVERS]      # the 15 biggest swings...
    movers.sort(key=lambda m: -m["change"])                                           # ...listed from the biggest gain down to the biggest drop
    played = [g for g in sorted(games, key=lambda g: -g["games"]) if g["games"] > 0][:TOP_GAMES]
    out = {"generatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "windowStart": since.strftime("%Y-%m-%d"), "windowEnd": now.strftime("%Y-%m-%d"),
           "people": len(roster), "movers": movers, "mostGames": played, "totalGames": sum(g["games"] for g in games)}
    json.dump(out, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return out

if __name__ == "__main__":
    o = main(sys.argv[1], sys.argv[2])
    print(json.dumps({k: (v if k not in ("movers", "mostGames") else len(v)) for k, v in o.items()}))
