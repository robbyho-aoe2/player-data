"""Nightly chat log for console games.

Reads the in-game chat out of AoE2 Companion's replay analysis for every console game that finished since the last run and keeps it:

  data/chat/log-YYYY-MM-DD.json   the messages of every game logged that night (only games that had chat)
  data/chat/seen.json             games already handled, plus games whose replay was not ready yet (retried for 3 days)
  data/chat-stats.json            running totals per player: games, games they chatted in, typed lines, number taunts, quick chats,
                                  and a few recent typed lines each (the "chattiest players" board reads this)
  data/chat-highlights.json       the last 21 days, per game: up to two typed lines, taunt counts and the message total
                                  (same shape the site's chat-highlights.json already uses, so Player Spotlight can read it)

Which games: ranked console 1v1 and team games plus unranked games, with at least one player from data/console-roster.json,
found through the roster players who played in the last two days. Each replay analysis is 4 to 15 MB, so the job paces itself,
stops after CHAT_BUDGET_MIN minutes and leaves anything it did not reach for the next night.

Chat clean-up is the same as the match page: lobby chat that the game replays at 0:00 is dropped, controller-button codes are
stripped, "( Attack player 2! )" style quick chats are marked, and messages from the computer player are ignored.

  python chat_log.py            (run from the repo root; CHAT_ROOT, CHAT_MAX_GAMES, CHAT_WINDOW_H, CHAT_BUDGET_MIN override the defaults)
"""
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API = 'https://data.aoe2companion.com/api'
UA = {'User-Agent': 'AoE2DataPipeline/1.0'}
ROOT = os.environ.get('CHAT_ROOT', '.')
MAX_GAMES = int(os.environ.get('CHAT_MAX_GAMES', '1500'))
WINDOW_H = int(os.environ.get('CHAT_WINDOW_H', '36'))
BUDGET_MIN = float(os.environ.get('CHAT_BUDGET_MIN', '100'))
LADDERS = {'rm_1v1_console', 'rm_team_console', 'unranked'}
PENDING_DAYS, KEEP_DAYS, HL_DAYS = 3, 4, 21
NO_PLAYER = 4294967295   # the computer player's profile id (-1 as an unsigned number)
T0 = time.time()


def log(*a):
    print(*a, flush=True)


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def parse_iso(s):
    return datetime.datetime.fromisoformat(s.replace('Z', '+00:00'))


def get(url, timeout=60, tries=4):
    """(status, json). 404 comes back as (404, None); rate limits and dropped connections are retried after a pause."""
    status = 0
    for a in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            status = e.code
            if e.code == 404:
                return 404, None
        except Exception:
            status = 0
        time.sleep(4 * (a + 1))
    return status, None


def secs(s):
    m = re.match(r'^(\d+):(\d+):(\d+(?:\.\d+)?)$', s or '')
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0


def clean(a):
    raw = a.get('allChat') or []
    ms = [dict(t=secs(c.get('timestamp')), lobby=c.get('origination') == 'lobby', team=c.get('audience') == 'team',
               num=c.get('player'), text=str(c.get('message') or '')) for c in raw]
    key = lambda m: f"{m['num']}|{m['text']}"
    lobby_keys = {key(m) for m in ms if m['lobby']}
    groups = {}
    for m in ms:
        if not m['lobby']:
            groups.setdefault(round(m['t'], 3), []).append(m)
    replay = set()
    for g in groups.values():
        if len(g) >= 2 and all(key(m) in lobby_keys for m in g):
            replay.update(id(m) for m in g)
    out, seen = [], set()
    for m in ms:
        if id(m) in replay or (not m['lobby'] and m['t'] < 1 and key(m) in lobby_keys):
            continue
        i = ('L' if m['lobby'] else 'G') + f"{m['t']:.3f}|" + key(m)
        if i in seen:
            continue
        seen.add(i)
        q = re.match(r'^(?:<gamepad_\w+>)*\d+: \( (.*) \)$', m['text'])
        m['quick'] = bool(q)
        m['text'] = (q[1] if q else re.sub(r'<platform_icon_\w+>?', '', re.sub(r'<gamepad_\w+>', '', m['text']))).strip()
        if m['text']:
            out.append(m)
    return out


def load(path, default):
    try:
        with open(os.path.join(ROOT, path), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj):
    full = os.path.join(ROOT, path)
    os.makedirs(os.path.dirname(full) or '.', exist_ok=True)
    with open(full, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))


def candidates(roster, state):
    """Finished console games from the last WINDOW_H hours that have not been logged yet, newest first."""
    ci = {c: i for i, c in enumerate(roster['cols'])}
    ids = {p[0] for p in roster['players']}   # column 0 is the profile id
    since_day = (now() - datetime.timedelta(days=2)).date().isoformat()
    active = [p[0] for p in roster['players'] if max(p[ci['last1v1']] or '', p[ci['lastTeam']] or '') >= since_day]
    log(f'{len(roster["players"])} roster players, {len(active)} active in the last two days')
    cutoff = now() - datetime.timedelta(hours=WINDOW_H)
    found, ok_requests, requests = {}, 0, 0
    for i in range(0, len(active), 20):
        chunk = active[i:i + 20]
        for page in (1, 2, 3):
            requests += 1
            st, j = get(f"{API}/matches?profile_ids={','.join(map(str, chunk))}&page={page}&per_page=40")
            if j is None:
                break
            ok_requests += 1
            ms = j if isinstance(j, list) else j.get('matches', [])
            oldest = None
            for m in ms:
                f = m.get('finished')
                if not f:
                    continue
                ft = parse_iso(f)
                oldest = ft if oldest is None or ft < oldest else oldest
                if ft < cutoff or m.get('leaderboardId') not in LADDERS or m.get('abandoned'):
                    continue
                if str(m['matchId']) in state['seen'] or str(m['matchId']) in state['pending']:
                    continue
                if not any(p.get('profileId') in ids for t in m.get('teams', []) for p in t.get('players', [])):
                    continue
                found[m['matchId']] = {'f': f, 't': m.get('started'), 'lb': m['leaderboardId'], 'mp': m.get('mapName')}
            if not ms or (oldest is not None and oldest < cutoff):
                break
            time.sleep(0.15)
        time.sleep(0.2)
    if requests and not ok_requests:
        log('::error::the match list never answered; nothing was logged')
        sys.exit(1)
    log(f'{len(found)} new finished games in the last {WINDOW_H} hours ({ok_requests}/{requests} list requests answered)')
    return found


def main():
    roster = load('data/console-roster.json', None)
    if not roster:
        log('::error::data/console-roster.json is missing')
        sys.exit(1)
    state = load('data/chat/seen.json', {'seen': {}, 'pending': {}})
    state.setdefault('seen', {})
    state.setdefault('pending', {})
    stats = load('data/chat-stats.json', {'since': now().date().isoformat(), 'games': 0, 'players': {}})
    hl = load('data/chat-highlights.json', {'games': {}})
    hl.setdefault('games', {})

    todo = {}
    for mid, meta in state['pending'].items():       # replays that were not ready on an earlier night
        todo[int(mid)] = meta
    todo.update(candidates(roster, state))
    order = sorted(todo, key=lambda k: todo[k]['f'], reverse=True)
    if len(order) > MAX_GAMES:
        for mid in order[MAX_GAMES:]:                 # past the nightly cap: wait for tomorrow
            state['pending'][str(mid)] = todo[mid]
        order = order[:MAX_GAMES]
    log(f'{len(order)} games to read')

    day_games, done, waiting = [], 0, 0
    for n, mid in enumerate(order, 1):
        if (time.time() - T0) / 60 > BUDGET_MIN:
            for rest in order[n - 1:]:
                state['pending'][str(rest)] = todo[rest]
            log(f'time budget used up after {n - 1} games; the other {len(order) - n + 1} wait for tomorrow')
            break
        meta = todo[mid]
        st, a = get(f'{API}/matches/{mid}/analysis?language=en', timeout=150)
        age = (now() - parse_iso(meta['f'])).days
        if a is None:
            if age < PENDING_DAYS:
                state['pending'][str(mid)] = meta     # replay not processed yet (or a timeout): try again tomorrow
                waiting += 1
            else:
                state['seen'][str(mid)] = meta['f']   # give up on this one
                state['pending'].pop(str(mid), None)
            continue
        state['seen'][str(mid)] = meta['f']
        state['pending'].pop(str(mid), None)
        done += 1
        by = {p['number']: (p.get('profileId'), p.get('name') or '') for p in a.get('players', [])}
        human = {k: v for k, v in by.items() if v[0] and v[0] != NO_PLAYER and v[1].strip()}
        msgs = [m for m in clean(a) if m['num'] in human]
        tally = {}
        for pid, name in human.values():
            row = stats['players'].setdefault(str(pid), [name, 0, 0, 0, 0, 0, []])   # name, games, chatted in, typed, taunts, quick, recent lines
            row[0] = name
            row[1] += 1
            tally[pid] = row
        stats['games'] += 1
        chatted = set()
        for m in msgs:
            if m['lobby']:
                continue                               # the board counts in-game chat only
            pid, name = human[m['num']]
            row = tally[pid]
            if pid not in chatted:
                chatted.add(pid)
                row[2] += 1
            if m['quick']:
                row[5] += 1
            elif re.fullmatch(r'\d{1,3}', m['text']):
                row[4] += 1
            else:
                row[3] += 1
                if len(m['text']) >= 3:
                    row[6] = (row[6] + [m['text'][:120]])[-5:]
        if msgs:
            day_games.append({'id': mid, 't': meta.get('t'), 'lb': meta['lb'], 'mp': meta.get('mp'),
                              'p': [[k, v[0], v[1]] for k, v in human.items()],
                              'c': [[round(m['t'], 1), m['num'], m['text'], ('q' if m['quick'] else '') + ('t' if m['team'] else '') + ('l' if m['lobby'] else '')] for m in msgs]})
            typed = sorted([m for m in msgs if not m['quick'] and not re.fullmatch(r'\d{1,3}', m['text'])], key=lambda m: -len(m['text']))[:2]
            taunts = {}
            for m in msgs:
                if not m['lobby'] and not m['quick'] and re.fullmatch(r'\d{1,3}', m['text']):
                    taunts[human[m['num']][1]] = taunts.get(human[m['num']][1], 0) + 1
            hl['games'][str(mid)] = {'t': meta.get('t'), 'n': len(msgs),
                                     'l': [{'w': human[m['num']][1], 'p': human[m['num']][0], 't': int(m['t']), 'b': m['lobby'], 'x': m['text'][:140]} for m in typed],
                                     'k': sorted(taunts.items(), key=lambda kv: -kv[1])}
        if n % 25 == 0:
            log(f'{n}/{len(order)} read, {len(day_games)} with chat')
        time.sleep(0.25)

    # keep the files small: forget old handled games and old highlights
    keep_from = (now() - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    state['seen'] = {k: v for k, v in state['seen'].items() if v >= keep_from}
    state['pending'] = {k: v for k, v in state['pending'].items() if v['f'] >= keep_from}
    hl_from = (now() - datetime.timedelta(days=HL_DAYS)).isoformat()
    hl['games'] = {k: v for k, v in hl['games'].items() if (v.get('t') or '9') >= hl_from}
    hl.update(generated=now().strftime('%Y-%m-%dT%H:%MZ'),
              note='In-game chat per match from the nightly chat log: up to two typed lines, a taunt count per player and the total message count. Last 21 days.')
    stats['updated'] = now().strftime('%Y-%m-%dT%H:%MZ')
    state['updated'] = stats['updated']

    if day_games:
        save(f'data/chat/log-{now().date().isoformat()}.json', {'date': now().date().isoformat(), 'games': day_games})
    save('data/chat/seen.json', state)
    save('data/chat-stats.json', stats)
    save('data/chat-highlights.json', hl)
    log(f'done: {done} games read, {len(day_games)} with chat, {waiting} not ready yet, {len(state["pending"])} waiting in total')


if __name__ == '__main__':
    main()
