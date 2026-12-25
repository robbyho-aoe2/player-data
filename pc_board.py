"""Collect both PC ranked ladders from AoE2 Companion into one small file for the site's leaderboard.

Writes a JSON file: {"asOf", "totals", "cols", "players": [[id, name, country, 1v1 rating, peak, games, team rating, peak, games, last day]]}.
"last day" is the day (days since 1970) of the last ranked game on either ladder, 0 if unknown.
The ladder only comes 100 players at a time (about 1,150 requests), so requests go one after another with a short pause.
Nothing is written unless nearly all of both ladders arrived, so a bad run leaves the last good file in place.
PC_BOARD_MAX_PAGES limits the pages per ladder, for testing.
"""
import calendar
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = 'https://data.aoe2companion.com/api/leaderboards/'
HEADERS = {'User-Agent': 'AoE2DataPipeline/1.0'}
LADDERS = ['rm_1v1', 'rm_team']
PER_PAGE = 100
PAUSE = 0.25


def get(url):
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=45) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as e:
            wait = 5 * 2 ** attempt
            print(f'  retry in {wait}s: {e}', flush=True)
            time.sleep(wait)
    raise SystemExit(f'gave up on {url}')


def day(stamp):
    try:
        return calendar.timegm(time.strptime(stamp[:19], '%Y-%m-%dT%H:%M:%S')) // 86400
    except (TypeError, ValueError):
        return 0


def ladder(lb, max_pages):
    found, total, page, empty = {}, 0, 1, 0
    while True:
        j = get(f'{API}{lb}?page={page}&per_page={PER_PAGE}&language=en')
        got = j.get('players') or []
        total = j.get('total') or total
        for p in got:
            found[p['profileId']] = p
        if page % 50 == 0:
            print(f'  {lb}: page {page}, {len(found)} of {total}', flush=True)
        # a page in the middle can come back a player or two short, so the total decides where the ladder ends, not the page size
        empty = 0 if got else empty + 1
        if page * PER_PAGE >= total or page >= max_pages or empty >= 3:
            return found, total
        page += 1
        time.sleep(PAUSE)


def main(out):
    max_pages = int(os.environ.get('PC_BOARD_MAX_PAGES') or 100000)
    rows, totals = {}, {}
    for i, lb in enumerate(LADDERS):
        found, total = ladder(lb, max_pages)
        print(f'{lb}: {len(found)} of {total}', flush=True)
        # players move while the pages are read, so a few can slip between two pages
        if max_pages == 100000 and len(found) < total * 0.95:
            raise SystemExit(f'{lb} came back short, not writing')
        totals[lb] = total
        for pid, p in found.items():
            row = rows.get(pid)
            if row is None:
                row = rows[pid] = [pid, p.get('name') or str(pid), p.get('country') or ''] + [None] * (3 * len(LADDERS)) + [0]
            row[3 + 3 * i:6 + 3 * i] = [p.get('rating'), p.get('maxRating'), p.get('games')]
            row[-1] = max(row[-1], day(p.get('lastMatchTime')))
    board = {
        'asOf': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'totals': totals,
        'cols': ['id', 'name', 'country', '1v1', '1v1 peak', '1v1 games', 'team', 'team peak', 'team games', 'last day'],
        'players': list(rows.values()),
    }
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(board, f, ensure_ascii=False, separators=(',', ':'))
    print(f'{len(rows)} players, {os.path.getsize(out) // 1024} KB')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'pc-board.json')
