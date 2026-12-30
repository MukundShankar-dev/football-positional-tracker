"""Inspect a saved Live Pitch feed. Does not start inference or read tracking labels."""
import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median

MAX_NEAR_M = 15.0    # same distance as MATCH_M in the live matcher
FAST_MPS = 12.0      # a flag for review, not a physical limit
CURRENT = 'current_frame'


def describe(values):
    if not values:
        return {'n': 0}
    values = sorted(values)
    t = .95 * (len(values)-1)
    low, high = math.floor(t), math.ceil(t)
    p95 = values[low] + (t-low)*(values[high]-values[low])
    return {'n': len(values), 'median': round(median(values), 4),
            'p95': round(p95, 4), 'max': round(values[-1], 4)}


def points(player):
    raw, matched = player['model'], player['xy']
    reject = player['seen'] == 'near' and math.dist(raw, matched) > MAX_NEAR_M
    return {'raw': raw, 'matched': matched, 'capped': raw if reject else matched}


def comparable(a,b):
    if a is None or a['visual_evidence'] != CURRENT or b['visual_evidence'] != CURRENT:
        return False
    if not (0 < b['time_s']-a['time_s'] <= 5 and 0 < b['recv']-a['recv'] <= 5):
        return False
    def lineup(row):
        return {k:(p['slot'],p['known']) for k,p in row['players'].items()}
    return (lineup(a) == lineup(b) and a['home_attacks'] == b['home_attacks']
            and a.get('shot') == b.get('shot') and a['mode'] == b['mode'])


def summarize(events):
    counts, evidence, shifts = Counter(), Counter(), []
    calls, delays, ages, intervals = {}, [], [], []
    speeds = {k:[] for k in ('raw','matched','capped')}
    previous = None
    direction = Counter()
    flags = []
    for line,row in enumerate(events, 1):
        if row['type'] != 'positions':
            if row.get('paused') or row.get('enabled') is False or row.get('type')=='error':
                previous = None
            continue
        players = row['players']
        if 'direction_guess' in row:
            direction['usable_views'] += row['direction_usable']
            direction['overridden'] += row['direction_guess'] != row['home_attacks']
            if previous and 'direction_guess' in previous and row['time_s'] > previous['time_s']:
                direction['raw_changes'] += row['direction_guess'] != previous['direction_guess']
                direction['selected_changes'] += row['home_attacks'] != previous['home_attacks']
        if (len(players) != 22 or {p['slot'] for p in players.values()} != set(range(22))
                or any(not re.fullmatch(r'(home|away):[0-9]+', k) for k in players)):
            raise ValueError(f'Unexpected roster at line {line}')
        if previous is not None and 0 < row['time_s']-previous['time_s'] <= 5:
            intervals.append(row['time_s']-previous['time_s'])
        evidence[row['visual_evidence']] += 1
        route = row['mode']
        if route == 'hybrid':
            if row['reply_age'] is None:
                route = 'hybrid_waiting'
            else:
                ages.append(row['reply_age'])
        calls.setdefault(route, []).append(row['latency_s'])
        delays.append(row['recv']-row['stamp']/1000)
        if row['visual_evidence'] == CURRENT:
            counts['over_22_people'] += len(row['people']) > 22
            counts['unassigned_people'] += sum(person['shirt'] is None for person in row['people'])
            compare = comparable(previous,row)
            for key,player in players.items():
                delta = math.dist(player['xy'],player['model'])
                counts[player['seen']] += 1
                counts['held_guesses'] += bool(player.get('held'))
                counts['adjusted_keepers'] += bool(player.get('adjusted'))
                large = player['seen']=='near' and delta > MAX_NEAR_M
                if player['seen']=='near':
                    shifts.append(delta)
                velocity = {}
                if compare:
                    dt = row['time_s']-previous['time_s']
                    prior = points(previous['players'][key])
                    for mode,xy in points(player).items():
                        speed = math.dist(prior[mode],xy)/dt
                        speeds[mode].append(speed)
                        velocity[mode+'_mps'] = round(speed,4)
                if large or (compare and any(x[-1] > FAST_MPS for x in speeds.values())):
                    flags.append(dict(line=line,time_s=row['time_s'],shirt=key,seen=player['seen'],
                                      model_x=player['model'][0],model_y=player['model'][1],
                                      matched_x=player['xy'][0],matched_y=player['xy'][1],
                                      shift_m=round(delta,3),over_15m_near=large,**velocity))
        previous = row
    result = dict(updates=sum(evidence.values()),evidence=dict(evidence),direction=dict(direction),interval_s=describe(intervals),
                  inference_s={k:describe(vals) for k,vals in calls.items()},
                  capture_to_listener_s=describe(delays),reply_age_s=describe(ages),
                  current_detections=dict(counts),near_shift_m=describe(shifts),
                  near_over_15m=sum(d>MAX_NEAR_M for d in shifts),
                  movement_mps={k:dict(describe(vals),over_12=sum(v>FAST_MPS for v in vals))
                                for k,vals in speeds.items()})
    return result,flags


def review(path):
    data = path.read_bytes()
    if not data.endswith(b'\n'):
        raise ValueError('Recording ends mid-line. Review a snapshot of its complete lines.')
    result,flags = summarize(json.loads(line) for line in data.splitlines())
    result['events_sha256'] = hashlib.sha256(data).hexdigest()
    folder = path.parent
    columns = 'line time_s shirt seen model_x model_y matched_x matched_y shift_m over_15m_near raw_mps matched_mps capped_mps'
    with (folder/'flags.csv').open('w',newline='') as f:
        out = csv.DictWriter(f,fieldnames=columns.split())
        out.writeheader()
        out.writerows(flags)
    text = json.dumps(result,indent=2,allow_nan=False)
    (folder/'summary.json').write_text(text+'\n')
    print(text)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('events',type=Path)
    review(parser.parse_args().events)
