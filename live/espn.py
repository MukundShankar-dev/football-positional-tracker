"""Matches and lineups from ESPN's public scoreboard, in the shape the page's lineup form uses."""
import re
import time

import cv2
import numpy as np

BASE = 'https://site.api.espn.com/apis/site/v2/sports/soccer'
LEAGUES = {
    'eng.1': 'Premier League', 'esp.1': 'La Liga', 'ger.1': 'Bundesliga', 'ita.1': 'Serie A', 'fra.1': 'Ligue 1',
    'uefa.champions': 'Champions League', 'uefa.europa': 'Europa League', 'uefa.europa.conf': 'Conference League',
}
KEEP_S = 15                     # several open pages share one request
MIN_KIT_GAP = .15               # Lab distance. Closer kits cannot tell the teams apart


def role(position, formation, positions):
    """ESPN's position in this formation, as one of the model's roles."""
    back = formation[:1]
    if position in ('LB', 'RB'):
        side = position[0]
        return {'5': side+'WB', '3': side+'CB'}.get(back, position)
    if position in ('LM', 'RM'):
        if back == '3':
            return position[0]+'WB'
        # ESPN calls the holding pair of a 4-2-3-1 and the inner pair of a 4-3-3 LM and RM.
        return {'4-2-3-1': 'DM', '4-3-3': 'CM'}.get(formation, position)
    if position in ('CF-L', 'CF-R') and 'F' in positions:
        return {'L': 'LW', 'R': 'RW'}[position[-1]]
    if position == 'CM' and formation == '4-3-3':
        return 'DM'
    return {'G': 'GK', 'CD-L': 'LCB', 'CD-R': 'RCB', 'CD': 'MCB', 'SW': 'DM', 'DM': 'DM', 'CM': 'CM', 'CM-L': 'CM',
            'CM-R': 'CM', 'AM': 'AM', 'AM-L': 'LW', 'AM-R': 'RW', 'LF': 'LW', 'RF': 'RW', 'F': 'CF', 'CF-L': 'CF',
            'CF-R': 'CF', 'LCF': 'AM', 'RCF': 'AM'}.get(position, '')


def matches(board):
    """Games on now first, then the ones to come, then the finished ones."""
    out = []
    for e in board.get('events', []):
        sides = {c['homeAway']: c for c in e['competitions'][0]['competitors']}
        status = e['status']
        out.append(dict(id=e['id'], state=status['type']['state'], start=e['date'],
                        clock=status['type'].get('shortDetail') or status.get('displayClock', ''),
                        **{s: sides[s]['team'].get('shortDisplayName') or sides[s]['team']['displayName'] for s in sides},
                        score=[sides[s].get('score') for s in ('home', 'away')]))
    order = {'in': 0, 'pre': 1, 'post': 2}
    return sorted(out, key=lambda m: (order.get(m['state'], 3), m['start']))


def eleven(team, playing):
    """Eleven slots. While a game is on, substitutes take the slot of whoever they replaced."""
    roster = team.get('roster') or []
    starters = [p for p in roster if p.get('starter')]
    if len(starters) != 11:
        return None
    shape = team.get('formation') or ''
    positions = [(p.get('position') or {}).get('abbreviation', '') for p in starters]
    order = sorted(range(11), key=lambda i: int(starters[i].get('formationPlace') or 99))
    came_on = {}
    for p in roster:
        if p.get('subbedIn') and p.get('subbedInFor'):
            came_on[p['subbedInFor'].get('jersey')] = p
    out = []
    for i in order:
        p, off = starters[i], False
        if playing:
            for _ in roster:
                if p.get('jersey') not in came_on:
                    break
                p = came_on[p['jersey']]
            off = bool(p.get('subbedOut')) or any(x.get('redCard') for x in p.get('plays') or [])
        out.append(dict(jersey=str(p.get('jersey') or ''), name=p['athlete'].get('shortName') or p['athlete']['displayName'],
                        role=role(positions[i], shape, positions), off=off))
    return out


def lab(colour):
    """A page colour (#rrggbb) in the units of the scoreboard reader."""
    if not re.fullmatch('#[0-9a-f]{6}', colour):
        raise ValueError('Colours look like #1a2b3c')
    rgb = [int(colour[i:i+2], 16) for i in (1, 3, 5)]
    return cv2.cvtColor(np.uint8([[rgb[::-1]]]), cv2.COLOR_BGR2LAB)[0, 0].astype(np.float32)/255


def distinct(home, away):
    return float(np.linalg.norm(lab(home)-lab(away))) >= MIN_KIT_GAP


def lineup(summary):
    status = summary['header']['competitions'][0]['status']
    state = status['type']['state']
    out = dict(state=state, clock=status['type'].get('shortDetail') or status.get('displayClock', ''), teams=None)
    teams = {}
    for t in summary.get('rosters') or []:
        players = eleven(t, state == 'in')
        if players:
            colour = str((t.get('uniform') or {}).get('color') or '')
            teams[t['homeAway']] = dict(name=t['team'].get('shortDisplayName') or t['team']['displayName'], players=players,
                                        kit='#'+colour.lower() if re.fullmatch('[0-9a-fA-F]{6}', colour) else '')
    if set(teams) == {'home', 'away'}:
        kits = [teams[s]['kit'] for s in ('home', 'away')]
        if not all(kits) or not distinct(*kits):
            for t in teams.values():
                t['kit'] = ''
        out['teams'] = teams
    return out


class Espn:
    def __init__(self):
        self.session, self.cache = None, {}

    async def close(self):
        if self.session:
            await self.session.close()

    async def get(self, path, **params):
        from aiohttp import ClientSession, ClientTimeout
        key = (path, *params.values())
        when, value = self.cache.get(key, (-KEEP_S, None))
        if time.monotonic()-when < KEEP_S:
            return value
        if self.session is None:
            self.session = ClientSession(timeout=ClientTimeout(total=12), headers={'User-Agent': 'Mozilla/5.0'})
        async with self.session.get(f'{BASE}/{path}', params=params) as r:
            r.raise_for_status()
            value = await r.json(content_type=None)
        self.cache = {k: v for k, v in self.cache.items() if time.monotonic()-v[0] < KEEP_S}
        self.cache[key] = time.monotonic(), value
        return value

    async def matches(self, league):
        return matches(await self.get(f'{league}/scoreboard'))

    async def lineup(self, league, match):
        return lineup(await self.get(f'{league}/summary', event=match))
