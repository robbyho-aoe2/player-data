// Weekly openings study for "How to play this matchup" on aoe2autoscout.com.
// Ranked console 1v1s where BOTH players were rated 1600+: download the recording while it still exists, keep the raw
// orders of both sides (units, buildings, techs, age-up times, map, patch), then rebuild the summary by civ, map type
// and map. Raw records are kept so new questions can be answered after the recordings have expired.
//
//   data/openings/sides-YYYY-MM.json   one record per player per game (by the month the game was played)
//   data/openings/seen.json            games already handled: "ok", or "x1"/"x2" = recording not there (tried once/twice)
//   data/openings/summary.json         what the site reads
//   data/openings/report.md            the same, readable
//
// Run: node openings_weekly.mjs             collect the last DAYS days (default 10), then summarise
//      node openings_weekly.mjs --summary   only rebuild summary.json and report.md
//      node openings_weekly.mjs --seed <matches.json> <avail.json> <zipdir>   add recordings already on disk
// The replay reader (replay-order.js + replay-names.json, both from the civ-lookup repo) is read from READER_DIR.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const DIR = process.env.OUT_DIR || 'data/openings';
const READER = path.resolve(process.env.READER_DIR || 'reader');
const DAYS = Number(process.env.DAYS || 10), MAX_GAMES = Number(process.env.MAX_GAMES || 700), BUDGET_MIN = Number(process.env.BUDGET_MIN || 150);
const MIN = 1600, KEEP_S = 1800, H = { headers: { 'User-Agent': 'AoE2DataPipeline/1.0' } };
const RO = createRequire(import.meta.url)(path.join(READER, 'replay-order.js'));
const names = JSON.parse(fs.readFileSync(path.join(READER, 'replay-names.json'), 'utf8'));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const readJson = (f, dflt) => fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, 'utf8')) : dflt;

// ---------- map types ----------
const MAP_TYPES = {
  open: ['Arabia', 'Arabian Desert', 'Steppe', 'Runestones', 'Acropolis', 'Atacama', 'African Clearing', 'Haboob', 'Shrubland', 'Serengeti', 'Valley', 'Ghost Lake'],
  closed: ['Arena', 'Black Forest', 'Fortress', 'Hideout', 'Michi', 'Fortified Clearing', 'Amazon Tunnel', 'Forest Nothing'],
  nomad: ['Nomad', 'Land Nomad', 'Steppe Nomad'],
  water: ['Islands', 'Archipelago', 'Team Islands', 'Northern Isles', 'Migration', 'Pacific Islands'],
  hybrid: ['Mediterranean', 'Continental', 'Coastal', 'Baltic', 'Rivers', 'Four Lakes', 'Scandinavia', 'Salt Marsh', 'Coastal Forest', 'Highland', 'Socotra', 'Crater Lake', 'Mangrove Jungle', 'Bog Islands'],
};
const mapName = m => String(m || 'Unknown').replace(/^QS /, '');
const mapType = m => Object.keys(MAP_TYPES).find(t => MAP_TYPES[t].includes(m)) || 'other';

// ---------- collecting ----------
async function get(u) {
  for (let a = 0; a < 6; a++) {
    await sleep(750);   // AoE2 Companion: at most 16 requests in 10 s
    try {
      const r = await fetch(u, H);
      if (r.status === 429) { await sleep(20000); continue; }
      if (!r.ok) return null;
      return await r.json();
    } catch (e) { await sleep(5000 * (a + 1)); }
  }
  return null;
}

async function listGames(since) {
  const players = [];
  for (let page = 1; page < 30; page++) {
    const d = await get(`https://data.aoe2companion.com/api/leaderboards/rm_1v1_console?page=${page}&perPage=100`);
    if (!d || !d.players.length) break;
    players.push(...d.players.filter(p => p.rating >= MIN - 100));   // a little under the cut: ratings move
    if (d.players[d.players.length - 1].rating < MIN - 100) break;
  }
  console.log('players to check:', players.length);
  const games = new Map();
  for (const p of players) {
    for (let page = 1; page <= 10; page++) {
      const d = await get(`https://data.aoe2companion.com/api/matches?profile_ids=${p.profileId}&leaderboard_ids=rm_1v1_console&per_page=50&page=${page}`);
      if (!d || !d.matches || !d.matches.length) break;
      let old = false;
      for (const m of d.matches) {
        if (Date.parse(m.started) < since) { old = true; continue; }
        if (!m.finished || games.has(m.matchId)) continue;
        const ps = m.teams.flatMap(t => t.players);
        if (ps.length !== 2 || ps.some(x => !(x.rating >= MIN) || !x.civName || x.won == null)) continue;
        games.set(m.matchId, m);
      }
      if (old || d.matches.length < 50) break;
    }
  }
  return [...games.values()].sort((a, b) => Date.parse(a.started) - Date.parse(b.started));   // oldest first: they expire first
}

async function download(m) {
  for (const p of m.teams.flatMap(t => t.players)) {
    for (let attempt = 0; attempt < 3; attempt++) {
      await sleep(2300);
      try {
        const r = await fetch(`https://api.ageofempires.com/api/GameStats/AgeII/GetMatchReplay/?gameId=${m.matchId}&profileId=${p.profileId}&matchId=${m.matchId}`);
        if (r.status === 429) { await sleep(75000); continue; }
        if (r.ok) return { buf: await r.arrayBuffer(), who: p.profileId };
        downloadStatus[r.status] = (downloadStatus[r.status] || 0) + 1;
        break;   // this player's copy is not there, try the other one
      } catch (e) { await sleep(10000); }
    }
  }
  return null;
}
const downloadStatus = {};

// ---------- one recording -> two records ----------
const sec = ms => ms == null ? null : Math.round(ms / 1000);
async function records(raw, buf, who) {
  const d = await RO.fromBuffer(buf, raw, who, names);
  if (d.duration_ms < 8 * 60000) return [];
  const ps = raw.teams.flatMap(t => t.players), out = [];
  for (const pl of d.players) {
    const me = ps.find(x => x.profileId === pl.profile); if (!me) continue;
    const opp = ps.find(x => x.profileId !== pl.profile);
    const age = n => sec((pl.ages.find(a => a.name === n) || {}).click);
    const f = age('Feudal Age'), c = age('Castle Age');
    const units = [];
    for (const u of pl.units) {
      const t = sec(u.t); if (t > KEEP_S) continue;
      const last = units[units.length - 1];
      if (last && last[1] === u.name && t - last[0] <= 20) last[2] += u.n || 1; else units.push([t, u.name, u.n || 1]);
    }
    const isWall = n => /Wall|Gate/.test(n);
    out.push({
      id: raw.matchId, d: raw.started.slice(0, 10), patch: raw.patch ?? null, map: mapName(raw.mapName),
      civ: me.civName, opp: opp.civName, r: me.rating, or: opp.rating, won: !!me.won, dur: sec(d.duration_ms),
      f, c, i: age('Imperial Age'),
      v: ((pl.villagers && pl.villagers.created_to) || []).filter(x => f != null && x.t / 1000 < f).length,
      w: pl.buildings.filter(b => isWall(b.name) && (c == null || b.t / 1000 < c)).length,   // wall pieces placed before Castle
      u: units,
      b: pl.buildings.filter(b => !isWall(b.name) && b.name !== 'House' && b.t / 1000 <= KEEP_S).map(b => [sec(b.t), b.name]),
      x: pl.techs.filter(t => t.t / 1000 <= KEEP_S).map(t => [sec(t.t), t.name]),
    });
  }
  return out;
}

// ---------- labelling ----------
const GROUPS = {
  'Scouts': ['Scout Cavalry', 'Light Cavalry', 'Hussar', 'Eagle Scout', 'Camel Scout', 'Champi Scout'],
  'Men-at-Arms': ['Militia', 'Man-at-Arms', 'Flemish Militia', 'Long Swordsman', 'Two-Handed Swordsman'],
  'Champions': ['Champion'], 'Archers': ['Archer', 'Crossbowman', 'Arbalester'], 'Skirmishers': ['Skirmisher', 'Elite Skirmisher'],
  'Spearmen': ['Spearman', 'Pikeman', 'Halberdier'], 'Cavalry Archers': ['Cavalry Archer', 'Heavy Cavalry Archer', 'Mounted Crossbowman'],
  'Knights': ['Knight', 'Cavalier', 'Paladin', 'Steppe Lancer', 'Coustillier'], 'Camels': ['Camel Rider', 'Heavy Camel Rider'],
  'Elephants': ['Battle Elephant', 'Ballista Elephant', 'Elephant Archer'],
  'Gunpowder': ['Organ Gun', 'Hand Cannoneer'], 'Longbowmen': ['Longbowman'], 'Teutonic Knights': ['Teutonic Knight'], 'Mangudai': ['Mangudai'],
  'Throwing Axemen': ['Throwing Axeman'], 'Mamelukes': ['Mameluke'], 'Gbeto': ['Gbeto'],
  'Siege': ['Petard', 'Hussite Wagon', 'Battering Ram', 'Capped Ram', 'Siege Ram', 'Onager', 'Siege Onager', 'Heavy Scorpion', 'Siege Tower', 'Traction Trebuchet', 'Rocket Cart', 'Mangonel', 'Scorpion', 'Trebuchet', 'Bombard Cannon'],
};
const SHIPS = {
  'Galleys': ['Galley', 'War Galley', 'Galleon'], 'Fire ships': ['Fire Galley', 'Fire Ship', 'Fast Fire Ship'],
  'Demo ships': ['Demolition Raft', 'Demolition Ship', 'Heavy Demolition Ship'], 'Hulks': ['Hulk', 'War Hulk'],
  'Unique ships': ['Caravel', 'Elite Caravel', 'Longboat', 'Elite Longboat', 'Turtle Ship', 'Elite Turtle Ship', 'Junk', 'Dragon Ship', 'Canoe'],
  'Siege ships': ['Cannon Galleon', 'Elite Cannon Galleon', 'Catapult Galleon'],
};
const table = g => Object.fromEntries(Object.entries(g).flatMap(([k, v]) => v.map(n => [n, k])));
const LAND = table(GROUPS), WATER = table(SHIPS);
const IGNORE = new Set(['Fishing Ship', 'Trade Cart', 'Trade Cog', 'Transport Ship', 'Monk', 'Missionary', 'Llama', 'Villager']);

function classify(s) {
  if (s.f == null) return null;
  const tally = list => { const c = {}; for (const [, name, n] of list) { const g = WATER[name] || LAND[name] || 'Unique unit'; c[g] = (c[g] || 0) + n; } return Object.entries(c).sort((a, b) => b[1] - a[1]); };
  const fight = s.u.filter(u => !IGNORE.has(u[1]));
  const pre = fight.filter(u => s.c == null || u[0] < s.c), post = fight.filter(u => s.c != null && u[0] >= s.c).slice(0, 8);
  const land = tally(pre.filter(u => !WATER[u[1]])), sea = tally(pre.filter(u => WATER[u[1]]));
  const sum = a => a.reduce((n, x) => n + x[1], 0), nl = sum(land), ns = sum(sea);
  if (s.c == null && nl + ns < 3) return null;
  const name = (list, total) => list[0][1] / total >= 0.6 ? list[0][0] : (list[1] && list[1][1] / total >= 0.25 ? `${list[0][0]} + ${list[1][0]}` : 'Mixed');
  let label;
  if (ns >= 3 && ns >= nl) label = name(sea, ns) === 'Mixed' ? 'Mixed navy' : name(sea, ns);
  else if (nl < 3) label = 'Fast Castle';
  else {
    label = name(land, nl);
    if (label === 'Men-at-Arms' && s.u.filter(u => u[1] === 'Militia' && u[0] < s.f).reduce((n, u) => n + u[2], 0) >= 3) label = 'Men-at-Arms (drush)';
  }
  const then = tally(post)[0];
  return { label, then: then ? then[0] : null };
}

// ---------- summary ----------
function stats(set) {
  const count = key => { const c = {}; for (const s of set) if (s[key]) c[s[key]] = (c[s[key]] || 0) + 1; return Object.entries(c).sort((a, b) => b[1] - a[1]); };
  const pct = (list, k) => list.slice(0, k).map(([label, n]) => [label, Math.round(100 * n / set.length)]);
  const median = key => { const a = set.map(s => s[key]).filter(x => x != null).sort((x, y) => x - y); return a.length ? a[Math.floor(a.length / 2)] : null; };
  return { n: set.length, top: pct(count('label'), 3), then: pct(count('then'), 2), feudal: median('f'), castle: median('c') };
}
const groupBy = (list, key) => list.reduce((m, s) => ((m[key(s)] ||= []).push(s), m), {});
const collect = (groups, min) => Object.fromEntries(Object.entries(groups).filter(([, v]) => v.length >= min).sort((a, b) => b[1].length - a[1].length).map(([k, v]) => [k, stats(v)]));

function allSides() {
  return fs.readdirSync(DIR).filter(f => /^sides-\d{4}-\d{2}\.json$/.test(f)).sort().flatMap(f => readJson(path.join(DIR, f), []));
}

function summarise() {
  const sides = [];
  for (const s of allSides()) { const c = classify(s); if (c) sides.push({ ...s, ...c, type: mapType(s.map) }); }
  if (!sides.length) return;
  const civs = {};
  for (const [civ, set] of Object.entries(groupBy(sides, s => s.civ)).sort()) civs[civ] = { all: stats(set), types: collect(groupBy(set, s => s.type), 1), maps: collect(groupBy(set, s => s.map), 5) };
  const dates = sides.map(s => s.d).sort();
  const out = {
    updated: new Date().toISOString().slice(0, 10), from: dates[0], to: dates[dates.length - 1], games: new Set(sides.map(s => s.id)).size, sides: sides.length,
    mapTypes: MAP_TYPES, types: collect(groupBy(sides, s => s.type), 1), maps: collect(groupBy(sides, s => s.map), 10), civs,
  };
  fs.writeFileSync(path.join(DIR, 'summary.json'), JSON.stringify(out));
  const line = v => `${v.n} | ${v.top.map(([l, p]) => `${l} ${p}%`).join(', ')} | ${v.then.map(([l, p]) => `${l} ${p}%`).join(', ')}`;
  const tbl = obj => `| | Games | Opening | After Castle Age |\n|---|---|---|---|\n` + Object.entries(obj).map(([k, v]) => `| ${k} | ${line(v)} |`).join('\n') + '\n';
  const unknown = [...new Set(sides.filter(s => s.type === 'other').map(s => s.map))];
  let md = `# Console openings, 1600+ 1v1\n\n${out.games} games, ${out.sides} player records, ${out.from} to ${out.to}. Updated ${out.updated}. "Games" counts player records.\n\n` +
    `## By map type\n\n${tbl(out.types)}\n## By map (10+ records)\n\n${tbl(out.maps)}\nMaps not sorted into a type: ${unknown.join(', ') || 'none'}\n`;
  for (const [civ, v] of Object.entries(civs)) md += `\n## ${civ}\n\n${tbl({ 'All maps': v.all, ...v.types, ...v.maps })}`;
  fs.writeFileSync(path.join(DIR, 'report.md'), md);
  console.log(`summary: ${out.games} games, ${out.sides} records, ${out.from} to ${out.to}`);
}

// ---------- storage ----------
const seenFile = path.join(DIR, 'seen.json');
function save(fresh, seen) {
  for (const [month, list] of Object.entries(groupBy(fresh, s => s.d.slice(0, 7)))) {
    const f = path.join(DIR, `sides-${month}.json`), old = readJson(f, []), have = new Set(old.map(s => s.id));
    const all = old.concat(list.filter(s => !have.has(s.id))).sort((a, b) => a.id - b.id);
    fs.writeFileSync(f, '[\n' + all.map(s => JSON.stringify(s)).join(',\n') + '\n]\n');
  }
  fs.writeFileSync(seenFile, JSON.stringify(seen));
}

// ---------- main ----------
fs.mkdirSync(DIR, { recursive: true });
const seen = readJson(seenFile, {});
const args = process.argv.slice(2);
if (args[0] === '--seed') {
  const [, matchesFile, availFile, zipDir] = args;
  const games = new Map(readJson(matchesFile, []).map(m => [String(m.matchId), m]));
  const fresh = []; let bad = 0;
  for (const [id, a] of Object.entries(readJson(availFile, {}))) {
    const raw = games.get(id), f = path.join(zipDir, `${id}.zip`);
    if (a.res !== 'ok' || !raw || !fs.existsSync(f)) continue;
    const zip = fs.readFileSync(f);
    try { fresh.push(...await records(raw, zip.buffer.slice(zip.byteOffset, zip.byteOffset + zip.byteLength), a.who)); seen[id] = 'ok'; }
    catch (e) { bad++; }
  }
  save(fresh, seen);
  console.log(`seeded ${fresh.length} records, ${bad} unreadable`);
} else if (args[0] !== '--summary') {
  const started = Date.now(), since = started - DAYS * 864e5;
  const games = await listGames(since);
  const todo = games.filter(m => !seen[m.matchId] || (seen[m.matchId] === 'x1' && Date.parse(m.started) > started - 10 * 864e5)).slice(0, MAX_GAMES);
  console.log(`games in the last ${DAYS} days: ${games.length}, to fetch: ${todo.length}`);
  let fresh = [], got = 0, missing = 0, unreadable = 0, n = 0;
  for (const m of todo) {
    if (Date.now() - started > BUDGET_MIN * 60000) { console.log('time budget reached, the rest next week'); break; }
    const rec = await download(m);
    if (!rec) { missing++; seen[m.matchId] = seen[m.matchId] ? 'x2' : 'x1'; }
    else {
      got++;
      try { fresh.push(...await records(m, rec.buf, rec.who)); seen[m.matchId] = 'ok'; }
      catch (e) { unreadable++; seen[m.matchId] = 'x2'; if (unreadable < 5) console.log('unreadable', m.matchId, String(e.message).slice(0, 120)); }
    }
    if (++n % 25 === 0) { save(fresh, seen); console.log(`${n}/${todo.length}: ${got} recordings, ${missing} not available`); }
  }
  save(fresh, seen);
  console.log(`recordings ${got}, not available ${missing}, unreadable ${unreadable}, new records ${fresh.length}; download answers ${JSON.stringify(downloadStatus)}`);
  if (todo.length >= 10 && got === 0) { console.error('::error::No recording could be downloaded'); process.exit(1); }
}
summarise();
