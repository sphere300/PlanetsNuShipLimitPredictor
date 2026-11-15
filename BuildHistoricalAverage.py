import json
import math
import os
import re
import sys

# Builds the race benchmarks for the My Performance tab and the fill tables for the prediction
# from every game in CompleteGames
# and writes them into ShipLimitPredictor.js between the HISTORICAL_AVERAGE markers.
#
# For every race:
#   1. every player of that race in a completed game is a candidate
#   2. players who died before their game reached the ship limit are dropped
#      (games that never reached the limit count as dying before it)
#   3. the rest are ranked by finish place: survivors by their score % on the last turn, ahead of the eliminated
#      players, who are ordered by the finish rank the game gave them
#   4. the top half (rounded up) is kept and their share of their own ship limit is averaged per turn
# A player's ship limit is the galaxy limit shared over the players still in the game (Global limit)
# or their own PLS limit from their planet count (PLS), the same as the plugin.
# Horwasp freighters are not counted, the same as the plugin and the scoreboard.
# Usage: python BuildHistoricalAverage.py

projectFolder = os.path.dirname(os.path.abspath(__file__))
gamesFolder = os.path.join(projectFolder, 'CompleteGames')
pluginPath = os.path.join(projectFolder, 'ShipLimitPredictor.js')

# turns with fewer players than this are left out of a race's benchmark, so one long game doesn't make the tail
minPlayersPerTurn = 5

# ship limits with fewer completed games than this get no fill table of their own
minGamesPerFillTable = 10

horwaspRaceId = 12
turnFilePattern = re.compile(r'player(\d+)-turn(\d+)\.trn$')

def plsLimit(settings, planets):
    return max(settings.get('plsminships') or 0, (settings.get('plsextraships') or 0) + int(planets * (settings.get('plsshipsperplanet') or 0)))

# every player's file of a turn carries the same scores, so the first one that loads is used
def turnFiles(gameFolder):
    files = {}
    for name in sorted(os.listdir(gameFolder)):
        match = turnFilePattern.match(name)
        if match:
            files.setdefault(int(match.group(2)), []).append(name)
    return files

def loadTurn(gameFolder, names):
    for name in names:
        try:
            with open(os.path.join(gameFolder, name), encoding = 'utf-8') as f:
                return json.load(f)
        except (OSError, ValueError) as e:
            print('  unreadable', name, '-', e)
    return None

# every candidate player of the game: {raceid, place, percent, shares: {turn: share of own limit}}
def gamePlayers(gameFolder):
    turns = {}            #turn: {ownerid: (ships, planets, percent)}
    races = {}            #ownerid: raceid
    finishRanks = {}      #ownerid: finish rank of eliminated players
    settings = None
    for turn, names in sorted(turnFiles(gameFolder).items()):
        data = loadTurn(gameFolder, names)
        if data is None:
            continue
        settings = data['settings']
        for p in data.get('players') or []:
            races[p['id']] = p.get('raceid')
            if p.get('status') == 3 and p.get('finishrank'):
                finishRanks[p['id']] = p['finishrank']
        rows = {}
        for s in data.get('scores') or []:
            if s.get('turn', turn) != turn:
                continue
            ships = s.get('capitalships') or 0
            if races.get(s['ownerid']) != horwaspRaceId:
                ships += s.get('freighters') or 0
            rows[s['ownerid']] = (ships, s.get('planets') or 0, s.get('percent') or 0)
        if rows:
            turns[turn] = rows
    if not turns or settings is None:
        return [], None

    pls = settings.get('shiplimittype') == 1
    shares = {owner: {} for owner in races}
    lastAlive = {}
    limitTurn = None
    fills = {}            #turn: all ships / galaxy ship limit
    for turn in sorted(turns):
        alive = {owner: row for owner, row in turns[turn].items() if row[0] > 0 or row[1] > 0}
        if not alive:
            continue
        galaxyLimit = sum(plsLimit(settings, row[1]) for row in alive.values()) if pls else (settings.get('shiplimit') or 0)
        if galaxyLimit > 0:
            fills[turn] = sum(row[0] for row in alive.values()) / galaxyLimit
        if limitTurn is None and galaxyLimit > 0 and sum(row[0] for row in alive.values()) >= galaxyLimit:
            limitTurn = turn
        for owner, row in alive.items():
            lastAlive[owner] = turn
            limit = plsLimit(settings, row[1]) if pls else galaxyLimit / len(alive)
            if limit > 0 and owner in shares:
                shares[owner][turn] = row[0] / limit

    lastTurn = max(turns)
    final = turns[lastTurn]
    survivors = [o for o, row in final.items() if (row[0] > 0 or row[1] > 0) and o not in finishRanks]
    survivors.sort(key = lambda o: -final[o][2])
    places = {o: i + 1 for i, o in enumerate(survivors)}
    for owner, rank in finishRanks.items():
        places.setdefault(owner, rank)

    players = []
    for owner, raceid in races.items():
        if owner not in places or not shares.get(owner):
            continue
        # died before the ship limit: no limit reached at all, or last alive before the limit turn
        survived = owner in survivors
        if limitTurn is None or (not survived and lastAlive.get(owner, -1) < limitTurn):
            continue
        players.append({'raceid': raceid, 'place': places[owner], 'percent': final.get(owner, (0, 0, 0))[2], 'shares': shares[owner]})
    galaxy = {'pls': pls, 'limit': settings.get('shiplimit') or 0, 'fills': fills, 'limitTurn': limitTurn}
    return players, galaxy

# fractional turn the galaxy first reached this share of the ship limit, None if it never did
def turnAtFill(fills, level):
    previous = None
    for turn in sorted(fills):
        fill = fills[turn]
        if fill >= level:
            if previous is None or fill <= previous[1]:
                return turn
            return previous[0] + (level - previous[1]) / (fill - previous[1]) * (turn - previous[0])
        previous = (turn, fill)
    return None

games = sorted(g for g in os.listdir(gamesFolder) if re.fullmatch(r'game\d+', g) and os.path.isdir(os.path.join(gamesFolder, g)))
byRace = {}
galaxies = []
usedGames = 0
for game in games:
    try:
        players, galaxy = gamePlayers(os.path.join(gamesFolder, game))
    except (OSError, ValueError, KeyError) as e:
        print('Skipping', game, '-', e)
        continue
    usedGames += 1
    if galaxy:
        galaxies.append(galaxy)
    for p in players:
        p['game'] = game
        byRace.setdefault(p['raceid'], []).append(p)
    print(game, len(players), 'players kept')

raceAverages = {}
for raceid in sorted(byRace):
    candidates = sorted(byRace[raceid], key = lambda p: (p['place'], -p['percent']))
    top = candidates[:math.ceil(len(candidates) / 2)]
    sharesByTurn = {}
    for p in top:
        for turn, share in p['shares'].items():
            sharesByTurn.setdefault(turn, []).append(share)
    turns = []
    for turn in sorted(sharesByTurn):
        values = sharesByTurn[turn]
        if len(values) >= minPlayersPerTurn:
            turns.append([turn, round(sum(values) / len(values), 4), len(values)])
    raceAverages[raceid] = {'games': len(top), 'candidates': len(candidates), 'turns': turns}
    print('Race', raceid, '- top', len(top), 'of', len(candidates), 'players, places', [p['place'] for p in top], ',', len(turns), 'turns')

# Fill tables for the prediction: for each Global ship limit with enough games, the median turn on which the galaxy
# reached each 2% step of the limit (index i is i * 2% of the limit, the last entry is the limit itself).
# The plugin finds where the current game is on this table and how much faster or slower it has been filling
# than the table over the last 5 turns, then follows the table ahead from there. Backtested on these games it
# predicts the limit turn to within about 2 turns on average, against 5 to 6 for a straight line.
fillLevels = [i / 50 for i in range(51)]
fillTables = {}
byLimit = {}
for galaxy in galaxies:
    if not galaxy['pls'] and galaxy['limitTurn'] is not None:
        byLimit.setdefault(galaxy['limit'], []).append(galaxy)
for limit in sorted(byLimit):
    if len(byLimit[limit]) < minGamesPerFillTable:
        print('Ship limit', limit, '- only', len(byLimit[limit]), 'games, no fill table')
        continue
    table = []
    for level in fillLevels:
        values = sorted(t for t in (turnAtFill(g['fills'], level) for g in byLimit[limit]) if t is not None)
        median = values[len(values) // 2] if len(values) % 2 else (values[len(values) // 2 - 1] + values[len(values) // 2]) / 2
        table.append(round(max(median, table[-1] if table else 0), 2))
    fillTables[limit] = table
    print('Ship limit', limit, '-', len(byLimit[limit]), 'games, limit reached on turn', table[-1], 'by the median game')

fillLines = ',\n'.join('\t\t\t' + str(limit) + ': ' + json.dumps(table, separators = (',', ':')) for limit, table in fillTables.items())
lines = []
for raceid, race in raceAverages.items():
    lines.append('\t\t\t' + str(raceid) + ': { games: ' + str(race['games']) + ', candidates: ' + str(race['candidates']) +
        ', turns: ' + json.dumps(race['turns'], separators = (',', ':')) + ' }')
block = ('\t\t//HISTORICAL_AVERAGE_START - generated by BuildHistoricalAverage.py, do not edit by hand\n'
    '\t\t//raceid: {games: players in the top half, candidates: players who lived to the ship limit,\n'
    '\t\t//         turns: [[turn, average share of their own ship limit, players with that turn]]}\n'
    '\t\tbenchmarkGames: ' + str(usedGames) + ',\t//completed games the benchmarks come from\n'
    '\t\t//ship limit: median turn the galaxy reached 0%, 2%, 4% .. 100% of the ship limit\n'
    '\t\tfillTables: {\n' + fillLines + '\n'
    '\t\t},\n'
    '\t\traceAverages: {\n' + ',\n'.join(lines) + '\n'
    '\t\t},\n'
    '\t\t//HISTORICAL_AVERAGE_END')

with open(pluginPath, encoding = 'utf-8') as f:
    plugin = f.read()
markers = re.compile(r'\t*//HISTORICAL_AVERAGE_START.*?//HISTORICAL_AVERAGE_END', re.S)
if not markers.search(plugin):
    print('No HISTORICAL_AVERAGE markers found in', pluginPath)
    sys.exit(1)
plugin = markers.sub(lambda m: block, plugin, count = 1)
with open(pluginPath, 'w', encoding = 'utf-8', newline = '') as f:
    f.write(plugin)

print('Wrote race benchmarks from', usedGames, 'games to', pluginPath)
