"""Live inference around the frozen CNN export. Frames in, newest forecast out.

The model expects one uninterrupted, constant-rate video. LiveClock turns
whatever the browser delivers (drops, stalls, pauses) into that. Engine runs
the model on snapshots in its own thread so capture never waits for inference.
"""
import asyncio
from bisect import bisect_left
from collections import deque
from contextlib import contextmanager
import copy
import hashlib
import json
import math
import os
from pathlib import Path
from statistics import median
import sys
import threading
import time
import traceback
from types import SimpleNamespace

import cv2
import numpy as np
import torch

PROJECT = Path(__file__).resolve().parent.parent
BUNDLE = Path(os.getenv('POSITION_BUNDLE') or PROJECT/'runs/cnn-inference-v2').resolve()
if not (BUNDLE/'tracker.pt').is_file():
    raise SystemExit(f'No exported model in {BUNDLE}. Set POSITION_BUNDLE to an export directory.')
sys.path.insert(0, str(BUNDLE))

from espn import lab
import portable_cnn
import predict_positions as cli
from cnn_frames import FrameWindow
from formation_evidence import camera_boundaries
from gar import video_slots
from hybrid_feed import lineup_ids

FPS = 30
SIZE = 1280, 720            # resolution of the training broadcasts
GAP_S = 1.                  # longer silences are pauses, not dropped frames
STILL_S = 1.5               # identical pictures for this long are a paused player
STILL_DIFF = .15
STALL_S = 2.
HOLD_S = .2                 # do not start a prediction on a picture already this still
HISTORY_S = 95              # Inkling looks back at 15 and 90 seconds
HISTORY_STEP = 10
MATCH_M = 15.               # furthest a visible person may be from their forecast
KIT_M = 20.                 # metres of penalty for certainly the wrong kit
CONTINUITY_S = 5.           # expire short-term associations across long gaps
JUMP_MPS = 12.              # scrutinize unsupported moves, never clamp a shirt read
KEEPER_MPS = 8.             # soft movement budget for unconfirmed keeper positions
REMOTE_TIMEOUT_S = 25
REQUESTS = 3                # Inkling requests under way at once, so replies arrive more often
FRESH_S = 3.                # full hybrid correction through the first normal update
REPLY_AGE_S = 15            # older replies are dropped and the CNN carries on alone
READS_NEEDED = 2            # readings before an untyped number is believed
READ_GAP_S = 2.
CHECKPOINT = PROJECT/'runs/full/inkling-weighted-direction/step-1856/checkpoint.json'
CHECKPOINT_SHA = '4eefc8c65502c8bcb44614f3cb751962a8d90235d30149f3a0b1270009e60408'


class MotionFrame:
    """Share a single motion resize across repeats, optical passes and snapshots."""
    __slots__ = ('source', 'resized')

    def __init__(self, source):
        self.source = source
        self.resized = None

    def get(self, size, decoded=None):
        if self.resized is None:
            image = decoded if decoded is not None else self.source
            if image.ndim == 1:
                image = cv2.imdecode(image, cv2.IMREAD_COLOR)
            self.resized = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
            self.source = None
        return self.resized


class LiveWindow(FrameWindow):
    """The export's rolling window, plus cheap repeats and sparse older images."""
    def __init__(self):
        super().__init__(FPS)
        self.older = deque(maxlen=HISTORY_S*FPS//HISTORY_STEP)
        self.shot = 0
        self.route_version = 0
        self.motion_start = None

    def _remember(self):
        if self.index % HISTORY_STEP == 0:
            ok, jpg = cv2.imencode('.jpg', cv2.resize(self.full[-1], (640, 360), interpolation=cv2.INTER_AREA),
                                   [cv2.IMWRITE_JPEG_QUALITY, 90])
            if ok:
                self.older.append((self.index, jpg))

    def append(self, image, *, tiny=None, encoded=None):
        if (not isinstance(image, np.ndarray) or image.dtype != np.uint8 or
                image.ndim != 3 or image.shape[2] != 3 or not image.size):
            raise ValueError('Expected a nonempty uint8 BGR image with three channels')
        if self.shape is not None and image.shape != self.shape:
            raise ValueError('Frame dimensions changed')
        self.shape = image.shape
        self.index += 1
        # ingest transfers ownership of its fresh decode. Other callers can
        # reuse their buffers immediately, as in the exported FrameWindow.
        self.full.append(image if encoded is not None else image.copy())
        if tiny is None:
            tiny = cv2.resize(image, (128, 72), interpolation=cv2.INTER_AREA).transpose(2, 0, 1)
        self.small.append(tiny)
        # Optical flow reads every fourth frame from its previous observation.
        # Prepare those on capture, keep the original JPEG for off-stride reads.
        motion = MotionFrame(encoded if encoded is not None else self.full[-1])
        self.motion.append(motion)
        if self.motion_start is not None and (self.index-self.motion_start) % 4 == 0:
            motion.get(self.size, image)
        # Check adjacent source pictures, even between inference ticks. Require
        # a widespread change so a moving player or scoreboard won't split play.
        if len(self.small) > 1:
            diff = np.abs(self.small[-1].astype(np.int16)-self.small[-2]).mean(axis=0)
            if diff.mean() > 28 and (diff > 24).mean() > .45:
                self.shot += 1
        self._remember()

    def _get(self, images, index):
        item = super()._get(images, index)
        if images is self.motion:
            age = self.index-index
            return item.get(self.size, self.full[-1-age] if age < len(self.full) else None)
        return item

    def repeat(self):
        self.index += 1
        for images in (self.full, self.small, self.motion):
            images.append(images[-1])
        self._remember()

    def snapshot(self):
        self.motion_start = self.index
        other = copy.copy(self)
        for name in ('full', 'small', 'motion', 'older'):
            setattr(other, name, copy.copy(getattr(self, name)))
        return other

    def picture(self, index):
        """Image for the Inkling prompt: exact when recent, else the nearest saved one."""
        age = self.index-index
        for images in (self.full, self.motion):
            if 0 <= age < len(images):
                return self._get(images, index)
        i, jpg = min(self.older, key=lambda item: abs(item[0]-index))
        return cv2.imdecode(jpg, cv2.IMREAD_COLOR)


class LiveClock:
    """Place timestamped pictures on a constant frame grid that stops during pauses."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.window = LiveWindow()
        self.base = self.last = None
        self.still = 0.
        self.anchor = None          # picture at the start of the current quiet spell
        self.paused = False
        self.stamp = None

    def push(self, ts, image, stamp=None, *, encoded=None):
        """Return True if the window advanced. `ts` is in seconds."""
        if not math.isfinite(ts):
            raise ValueError('Invalid capture timestamp')
        if image.shape[1::-1] != SIZE:
            image = cv2.resize(image, SIZE, interpolation=cv2.INTER_AREA)
            encoded = None   # the supplied bytes no longer represent these pixels
        if self.last is None:
            self.base = self.last = ts
            self.window.append(image, encoded=encoded)
            self.stamp = stamp
            return True
        dt = ts-self.last
        if dt <= 0:
            return False
        self.last = ts
        if dt > GAP_S:
            self.base += dt-1/FPS
            dt = 1/FPS
        tiny = cv2.resize(image, (128, 72), interpolation=cv2.INTER_AREA).transpose(2, 0, 1)
        # Neighbouring frames of slow play look alike, so compare with the anchor.
        same = self.anchor is not None and np.abs(tiny.astype(np.int16)-self.anchor).mean() < STILL_DIFF
        if not same:
            self.anchor = tiny
        self.still = self.still+dt if same else 0.
        self.paused = self.still > STILL_S
        if self.paused:
            self.base += dt
            return False
        target = math.floor((ts-self.base)*FPS+1e-6)
        if target <= self.window.index:
            return False                       # source is faster than the grid
        while self.window.index < target-1:
            self.window.repeat()
        self.window.append(image, tiny=tiny, encoded=encoded)
        self.stamp = stamp
        return True


class Direction:
    """Keep the attacking side through cuts. Only wide play can overturn it."""
    def __init__(self):
        self.side = None                 # viewer override
        self.reset()

    def reset(self):
        self.selected = self.raw = None
        self.established = self.usable = self.changed = False
        self.views = deque()

    def observe(self, when, raw, detections):
        """Check the model's sign against recent team spacing along the pitch."""
        self.raw = raw
        home = [x for x, h in detections if h >= .6]
        away = [x for x, h in detections if h <= .4]
        self.usable = len(detections) >= 8 and min(len(home), len(away)) >= 2
        old = self.selected
        if self.side is not None:
            self.selected = self.side
            self.views.clear()
        elif self.usable:
            # The first close-up is only a provisional guess. Replace it on
            # the first usable wide shot, even if it points the other way.
            if not self.established:
                self.selected = raw
                self.established = True
            if self.views and not 0 < when-self.views[-1][0] <= 12:
                self.views.clear()
            gap = sum(away)/len(away) - sum(home)/len(home)
            self.views.append((when, raw, gap))
            while when-self.views[0][0] > 30:
                self.views.popleft()
            span, n = when-self.views[0][0], len(self.views)
            if n >= 5 and span >= 12:
                opposite = -self.selected
                votes = sum(sign == opposite for _, sign, _ in self.views)
                support = sum(g*opposite >= 2. for _, _, g in self.views)
                # A normal reversal needs agreement from both sources. A
                # sustained spatial consensus can outlive a stale model prior.
                if ((votes >= .6*n and support >= .6*n) or
                        (n >= 9 and span >= 24 and support >= .8*n)):
                    self.selected = opposite
                    self.views.clear()
        elif old is None:
            self.selected = raw
        self.changed = old is not None and old != self.selected
        return self.selected

    @contextmanager
    def active(self, measure, when):
        # The export chooses direction after detecting kits but before placing
        # any player. Intercept just that step for this live prediction.
        import validate_pitch_direction as module
        guess = module.cue_direction
        self.changed = False

        def chosen(*args):
            value = guess(*args)
            people = sorted(measure.people, key=lambda p: -p['confidence'])
            detections = [(p['xy'][0], h) for p, h in zip(people, measure.home.tolist())
                          if abs(p['xy'][0]) <= 52.5 and abs(p['xy'][1]) <= 34]
            return torch.full_like(value, self.observe(when, int(value.item()), detections))

        module.cue_direction = chosen
        try:
            yield
        finally:
            module.cue_direction = guess


ROLES = 'GK RB RCB LCB LB DM CM CM RW LW CF'.split()
BLANK = [dict(team=t, jersey=None, role='') for t in ('home', 'away') for _ in ROLES]


class Squad:
    """Eleven slots per side, any of which the viewer may leave without a number.

    The model needs 22 shirts, so blanks get unused stand-in numbers and usual
    roles. Those are never shown and never matched to a shirt reading. A number
    read off shirts often enough takes over the nearest stand-in.
    """
    def __init__(self, entries=BLANK):
        entries = [dict(e) for e in entries]
        if [sum(e.get('team') == t for e in entries) for t in ('home', 'away')] != [11, 11] or len(entries) != 22:
            raise ValueError('Expected eleven slots per side')
        self.entries = sorted(entries, key=lambda e: e['team'], reverse=True)
        for e in self.entries:
            n = e.get('jersey')
            if n is not None and (type(n) is not int or not 0 < n < 100):
                raise ValueError('Shirt numbers run from 1 to 99')
        typed = [(e['team'], e['jersey']) for e in self.entries if e.get('jersey')]
        if len(set(typed)) != len(typed):
            raise ValueError('Two players on the same side share a number')
        self.forget()

    def forget(self):
        self.found = {}                 # slot -> number read from the picture
        self.seen = {}                  # (team, number) -> times it was read
        self._build()

    def inherit(self, other):
        """Keep what was read when the viewer edits the lineup."""
        typed = {(e['team'], e.get('jersey')) for e in self.entries}
        self.seen = other.seen
        self.found = {i: n for i, n in other.found.items()
                      if not self.entries[i].get('jersey') and (self.entries[i]['team'], n) not in typed}
        self._build()

    def _build(self):
        self.players, self.known, self.slots = [], set(), {}
        for t, start in (('home', 0), ('away', 11)):
            rows = list(enumerate(self.entries))[start:start+11]
            real = {i: self.found.get(i) or e.get('jersey') for i, e in rows}
            spare = iter(n for n in range(1, 100) if n not in real.values())
            used = [e.get('role') for _, e in rows if e.get('role')]
            roles = list(ROLES)
            for r in used:
                if r in roles:
                    roles.remove(r)
            for i, e in rows:
                role = e.get('role') or ''
                if real[i] is None and not role and roles:
                    role = roles.pop(0)
                number = real[i] or next(spare)
                key = f'{t}:{number}'
                self.players.append(dict(team=t, jersey=number, name=e.get('name') or '', role=role))
                self.slots[key] = i
                if real[i]:
                    self.known.add(key)

    @property
    def complete(self):
        return len(self.known) == 22

    def read(self, when, hits, forecast):
        """Count shirt numbers that nobody typed. True if the roster changed."""
        changed = False
        for hit in hits:
            key = hit['player']
            if key in self.known:
                continue
            times = self.seen.setdefault(key, [])
            if not times or when-times[-1] >= READ_GAP_S:
                times.append(when)
            if len(times) < READS_NEEDED:
                continue
            team, number = key.split(':')
            free = [(math.dist(forecast[k], hit['xy']) if k in forecast else 1e3, i)
                    for k, i in self.slots.items()
                    if k.startswith(team) and k not in self.known and self.players[i]['role'] != 'GK']
            if free:
                self.found[min(free)[1]] = int(number)
                self._build()
                changed = True
        return changed


class ShirtReads:
    """Let the reader report any number, then give the model only known shirts."""
    def __init__(self):
        import track_four_view as module
        self.squad, self.hits = None, []
        original = module.detect

        def detect(video, frame, people, home, players, legibility, reader):
            squad = self.squad
            if squad is None or squad.complete:
                self.hits = original(video, frame, people, home, players, legibility, reader)
                return self.hits
            keepers = {(p['team'], p['jersey']) for p in players
                       if p.get('role') == 'GK' and f"{p['team']}:{p['jersey']}" in squad.known}
            everyone = [dict(team=t, jersey=n, role='GK' if (t, n) in keepers else '')
                        for t in ('home', 'away') for n in range(1, 100)]
            self.hits = original(video, frame, people, home, everyone, legibility, reader)
            return [h for h in self.hits if h['player'] in squad.known]
        module.detect = detect


class Kits:
    """Calibrate the display matcher from two visible kit groups in this match."""
    def __init__(self):
        self.samples = dict(home=deque(maxlen=150), away=deque(maxlen=150))
        self.centres = deque(maxlen=15)

    @staticmethod
    def _groups(scores):
        """Two medians, with enough support and a sparse region between them."""
        values = sorted(scores)
        if len(values) < 8:
            return None
        q = len(values) // 4
        split = bisect_left(values, (values[q]+values[-1-q])/2)
        for _ in range(5):
            away, home = values[:split], values[split:]
            if min(len(away), len(home)) < 3:
                return None
            low, high = median(away), median(home)
            new_split = bisect_left(values, (low+high)/2)
            if new_split == split:
                gap = home[len(home)//4] - away[-1-len(away)//4]
                if high-low >= .3 and gap >= .65*(high-low):
                    return low, high
                return None
            split = new_split
        return None

    def calibrate(self, scores):
        """Keep the last reliable scale through close-ups and single-team views."""
        pair = self._groups(scores)
        if pair is not None:
            self.centres.append(pair)
        if not self.centres:
            return scores
        low, high = map(median, zip(*self.centres))
        # Preserve already well-scaled scores. Otherwise give both teams
        # equal weight at their centres and stay neutral halfway between.
        if low <= .04 and high >= .96:
            return scores
        return [min(1., max(0., (v-low)/(high-low))) for v in scores]

    def observe(self, people, home):
        # The tracker pads scores out to a fixed width. Never fit to padding.
        calibrated = list(home[:len(people)])
        inside = np.flatnonzero(on_pitch([p['xy'] for p in people[:len(calibrated)]]))
        scores = self.calibrate([calibrated[i] for i in inside])
        for i, h in zip(inside, scores):
            calibrated[i] = h
            if h > .85 or h < .15:
                self.samples['home' if h > .5 else 'away'].append(people[i]['kit'][3:6])
        return calibrated

    def colours(self):
        out = {}
        for side, values in self.samples.items():
            if len(values) >= 8:
                lab = np.rint(np.median(values, axis=0)*255).astype(np.uint8)[None, None]
                b, g, r = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)[0, 0]
                out[side] = f'#{r:02x}{g:02x}{b:02x}'
        return out


def visible_area(lines):
    """Clip the pitch to the camera's half-planes. Empty when uncalibrated."""
    if not np.abs(lines[:, :2]).sum():
        return []
    shape = [(-52.5, -34.), (52.5, -34.), (52.5, 34.), (-52.5, 34.)]
    for a, b, c in lines.astype(float):
        out = []
        for p, q in zip(shape, shape[1:]+shape[:1]):
            dp, dq = a*p[0]+b*p[1]+c, a*q[0]+b*q[1]+c
            if dp >= 0:
                out.append(p)
            if (dp >= 0) != (dq >= 0):
                t = dp/(dp-dq)
                out.append((p[0]+t*(q[0]-p[0]), p[1]+t*(q[1]-p[1])))
        shape = out
        if not shape:
            return []
    return [[round(x, 2), round(y, 2)] for x, y in shape]


def assign(cost):
    """Minimum-cost matching of every row to its own column (rows <= columns)."""
    n, m = cost.shape
    u, v = np.zeros(n+1), np.zeros(m+1)
    owner, way = np.zeros(m+1, int), np.zeros(m+1, int)
    for i in range(1, n+1):
        owner[0], j0 = i, 0
        low, used = np.full(m+1, np.inf), np.zeros(m+1, bool)
        while True:
            used[j0] = True
            slack = cost[owner[j0]-1]-u[owner[j0]]-v[1:]
            better = ~used[1:] & (slack < low[1:])
            low[1:][better], way[1:][better] = slack[better], j0
            j1 = 1+int(np.argmin(np.where(used[1:], np.inf, low[1:])))
            step = low[j1]
            u[owner[used]] += step
            v[used] -= step
            low[~used] -= step
            j0 = j1
            if not owner[j0]:
                break
        while j0:
            owner[j0] = owner[way[j0]]
            j0 = way[j0]
    result = np.zeros(n, int)
    for j in range(1, m+1):
        if owner[j]:
            result[owner[j]-1] = j-1
    return result


def on_pitch(where):
    return (np.abs(np.asarray(where, float).reshape(-1, 2)) <= [52.5, 34.]).all(axis=1)


class Continuity:
    """Short, causal memory for display only. Never feed a guessed ID back to the CNN."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.when = self.side = None
        self.previous = {}
        self.velocity = {}

    def begin(self, when, side):
        dt = when-self.when if self.when is not None else 0.
        if side != self.side or not 0 < dt <= CONTINUITY_S:
            self.reset()
            dt = 0.
        self.when, self.side = when, side
        return dt

    def prefer(self, keys, where, cost, dt, keepers):
        # Use only consecutive detections for motion. Extrapolation gets
        # unreliable quickly, particularly as two teammates pass each other.
        for j, key in enumerate(keys):
            old = self.previous.get(key)
            if not old:
                continue
            last = np.asarray(old['xy'])
            if key in keepers:
                # A keeper wears a different kit. Proximity to a sudden
                # forecast jump is especially weak evidence for this role.
                cost[np.linalg.norm(where-last, axis=1) > KEEPER_MPS*dt, j] = MATCH_M+1
            if old['seen'] == 'guess':
                continue
            velocity = self.velocity.get(key, np.zeros(2))
            expected = last + min(dt, 1.5)*velocity
            weight = (.6 if old['seen'] in ('read', 'track') else .35)*math.exp(-dt/4)
            cost[:, j] += weight*np.linalg.norm(where-expected, axis=1)
            cost[np.linalg.norm(where-last, axis=1) > 3 + JUMP_MPS*dt, j] = MATCH_M+1

    def update(self, shown, dt, keepers):
        velocity = {}
        for key, p in shown.items():
            old = self.previous.get(key)
            if not old:
                continue
            delta = np.subtract(p['xy'], old['xy'])
            distance = np.linalg.norm(delta)
            if p['seen'] == 'guess' and key in keepers:
                # Move toward every forecast. Attenuate isolated spikes more
                # than corrections supported by consecutive model outputs.
                budget = KEEPER_MPS*dt
                if distance > budget:
                    confirmed = old.get('adjusted') and math.dist(old['model'], p['model']) <= budget
                    travel = budget if confirmed else budget**2/distance
                    xy = np.asarray(old['xy']) + delta*(travel/distance)
                    p.update(xy=xy.round(2).tolist(), adjusted=True)
            elif p['seen'] == 'guess':
                # Withhold one unsupported discontinuity. Allow confirmation
                # at the next observation, and never hold a recovered shirt.
                if distance > 4 + JUMP_MPS*dt and not old.get('held'):
                    p.update(xy=old['xy'], held=True)
            elif old['seen'] != 'guess' and distance <= JUMP_MPS*dt:
                velocity[key] = delta/dt
        self.previous, self.velocity = shown, velocity


def match_people(forecast, people, reads, keepers, history=None, dt=0., *, tracks=()):
    """Associate people one-to-one. A kit alone cannot establish identity."""
    if not people or not forecast:
        return {}
    keys = list(forecast)
    where = np.array([p['xy'] for p in people], float)
    kit = np.array([p['home'] for p in people], float)[:, None]
    home = np.array([k.startswith('home:') for k in keys])
    wrong = np.where(home, 1-kit, kit)
    wrong[:, [k in keepers for k in keys]] = .5
    gaps = np.linalg.norm(where[:, None]-np.array([forecast[k] for k in keys]), axis=2)
    cost = gaps + KIT_M*wrong
    if history is not None:
        history.prefer(keys, where, cost, dt, keepers)
    cost[(gaps > MATCH_M) | ~on_pitch(where)[:, None]] = MATCH_M+1
    for key, xy in reads.items():
        distances = np.linalg.norm(where-xy, axis=1)
        if key in forecast and distances.min() < 1.5:
            cost[distances.argmin(), keys.index(key)] = -500. if key in tracks else -1000.
    # Each detection can remain anonymous, including a confident kit match.
    cost = np.hstack([cost, np.full((len(people),)*2, MATCH_M)])
    return {keys[j]: i for i, j in enumerate(assign(cost)) if j < len(keys)}


def associate(forecast, people, hits, keepers, history=None, when=0., side=None):
    """Resolve only the identities supported by this frame and recent motion."""
    dt = history.begin(when, side) if history is not None else 0.
    reads = {k: hit['xy'] for k, hit in hits.items()}
    tracks = {k for k, hit in hits.items() if hit.get('kind') == 'track'}
    found = match_people(forecast, people, reads, keepers, history, dt, tracks=tracks)
    shown = {}
    for key, xy in forecast.items():
        model = [round(v, 2) for v in xy]
        if key in found:
            person = people[found[key]]
            person['shirt'] = key
            seen = 'near'
            if key in reads and math.dist(person['xy'], reads[key]) < 1.5:
                closest = min(people, key=lambda p: math.dist(p['xy'], reads[key]))
                if person is closest:
                    seen = 'track' if key in tracks else 'read'
            shown[key] = dict(xy=person['xy'], model=model, seen=seen)
        else:
            shown[key] = dict(xy=model, model=model, seen='guess')
    if history is not None:
        history.update(shown, dt, keepers)
    return shown


def evidence(tracker, players, forecast, history=None, when=0., side=None, kits=None):
    """Combine tracker coordinates with this frame's projected people and shirt evidence."""
    m = tracker.measure
    ordered = sorted(m.people, key=lambda p: -p['confidence'])
    raw = m.home.tolist() if ordered else []
    home = kits.observe(ordered, raw) if kits is not None else raw
    people = [dict(xy=[round(v, 2) for v in p['xy']], home=round(h, 3),
                   raw_home=round(original, 3), shirt=None)
              for p, h, original in zip(ordered, home, raw)]
    last = tracker.optical.last
    hits = {hit['player']: hit for hit in (last[3] if last and last[0] == when else [])}
    keepers = {f"{p['team']}:{p['jersey']}" for p in players if p.get('role') == 'GK'}
    shown = associate(forecast, people, hits, keepers, history, when, side)
    people = [p for p in people if p['shirt'] or on_pitch(p['xy'])[0]]
    return shown, people, visible_area(camera_boundaries(m.camera))


class Reply:
    """One Inkling request. Collected when it arrives, never waited for."""
    def __init__(self, future, when, players):
        self.future, self.when = future, when
        self.who = signature(players)
        self.deadline = time.monotonic()+REMOTE_TIMEOUT_S
        self.visual = None              # the visual forecast for the same picture
        self.text = self.error = None

    def done(self):
        if self.text is None and self.error is None:
            if self.future.done():
                try:
                    text, stop = self.future.result()
                    fields = text.split()
                    if (stop == 'stop' and len(fields) == 47 and fields[0] in ('L', 'R')
                            and all(abs(int(v)) <= 300 for v in fields[1:])):
                        self.text = text
                    else:
                        self.error = 'incomplete reply'
                except Exception as exc:
                    self.error = f'{type(exc).__name__}: {exc}'
            elif time.monotonic() > self.deadline:
                self.future.cancel()
                self.error = 'timed out'
        return self.text is not None or self.error is not None


class Moved:
    """An earlier reply, carried along with play since then.

    The tracker reads this only after making its visual forecast, so the shift
    can use the current one. On validation an unshifted reply ten seconds old
    was worse than none. Shifted, it kept most of the gain.
    """
    def __init__(self, reply, current):
        self.reply, self.current = reply, current

    def __bool__(self):
        return True

    def text(self):
        words, then = self.reply.text.split(), self.reply.visual
        shift = np.rint(np.mean([np.subtract(self.current[k], xy) for k, xy in then.items()], axis=0)).astype(int)
        words[1:3] = (str(int(v)+d) for v, d in zip(words[1:3], shift))
        return ' '.join(words)

    def strip(self):
        return self.text()

    def split(self, *args, **kwargs):
        return self.text().split(*args, **kwargs)


def signature(players):
    return sorted((p['team'], p['jersey'], p.get('role') or '') for p in players)


def reply_weight(age):
    """Fraction of the usual Inkling contribution at the hybrid fusion step."""
    return max(0., min(1., (REPLY_AGE_S-age)/(REPLY_AGE_S-FRESH_S)))


def fade_reply(appearance, aligned, weight):
    # The frozen fusion averages these two inputs, then applies fresh jersey
    # evidence. Fade only the remote residual, leaving that evidence intact.
    if aligned is None or weight == 1.:
        return aligned
    return {k: [x + weight*(y-x) for x, y in zip(xy, aligned[k], strict=True)]
            for k, xy in appearance.items()}


class Remote:
    """The Tinker half of the hybrid. Created only when hybrid is switched on."""
    def __init__(self):
        from dotenv import load_dotenv
        load_dotenv(PROJECT/'.env', interpolate=False)
        if not os.getenv('TINKER_API_KEY'):
            raise ValueError('Hybrid needs TINKER_API_KEY in .env')
        raw = CHECKPOINT.read_bytes()
        if hashlib.sha256(raw).hexdigest() != CHECKPOINT_SHA:
            raise ValueError('Unexpected hybrid checkpoint')
        import tinker
        import full_inkling
        from inkling import inkling_renderer
        self.template = json.loads((PROJECT/'runs/full/inkling/setup.json').read_bytes())['template']
        self.full_inkling = full_inkling
        self.renderer = inkling_renderer()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name='tinker').start()

        async def connect():
            self.service = tinker.ServiceClient(display_name='Soccer positions live')
            return await self.service.create_sampling_client(model_path=json.loads(raw)['sampler'])
        self.client = asyncio.run_coroutine_threadsafe(connect(), self.loop).result(60)

    def ask(self, window, slots, players, teams):
        from inkling import sample_answer
        from locate_history_frames import attach_video_history
        video = Path('live')
        row = dict(id=f'{video.name}@{slots[-1]}', video=str(video), slots=slots, fps=window.fps, roster=players, teams=teams)
        attach_video_history(row, video, 0)

        class Capture:
            def __init__(self, _): self.index = 0
            def set(self, _, index): self.index = index
            def read(self): return True, window.picture(self.index)
            def release(self): pass
        # Reuse the trained prompt builder verbatim, with pictures from memory.
        module, real = self.full_inkling, cv2
        module.cv2 = SimpleNamespace(**{k: getattr(real, k) for k in (
            'CAP_PROP_POS_FRAMES', 'INTER_AREA', 'IMWRITE_JPEG_QUALITY', 'resize', 'imencode')}, VideoCapture=Capture)
        try:
            chat = module.prompt(row, self.template)
        finally:
            module.cv2 = real
        return Reply(asyncio.run_coroutine_threadsafe(
            sample_answer(self.client, self.renderer, chat), self.loop), window.index/window.fps, players)


class Engine:
    def __init__(self, publish, device='auto', interval=3.):
        self.publish = publish          # called from the worker thread
        self.device, self.interval = device, interval
        self.wake = threading.Condition()
        self.clock = LiveClock()
        self.generation = 0
        self.enabled = False
        self.mode = 'cnn'
        self.attacks = None             # 'L', 'R' or None to let the model decide
        self.direction = Direction()
        self.squad, self.teams = Squad(), {}
        self.reads = None
        self.kits = Kits()
        self.worn = None                # both kit colours, when the viewer gave them
        self.tracker = self.remote = None
        self.pending, self.answer = [], None    # Inkling requests for the hybrid
        self.visual, self.retry = {}, 0.
        self.history, self.context = Continuity(), None
        self.reply_weight = 0.
        self.route_version = 0
        self.connecting = False
        self.state, self.detail = 'loading', ''
        self.stopped = False
        self.arrived = None             # when the last picture came in
        self.stalled = False
        self.thread = threading.Thread(target=self._run, daemon=True, name='inference')

    # Called from the server.
    def start(self):
        self.thread.start()

    def stop(self):
        with self.wake:
            self.stopped = True
            self.wake.notify()

    def frame(self, ts, image, stamp, *, encoded=None):
        with self.wake:
            self.arrived = time.monotonic()
            before = self.clock.paused
            if self.clock.push(ts, image, stamp, encoded=encoded):
                self.wake.notify()
            changed = before != self.clock.paused
        if changed:
            self._status()

    def reset(self):
        """Forget the past: another match, a seek, or a new capture."""
        with self.wake:
            self.clock.reset()
            self.arrived = None
            self.squad = Squad(self.squad.entries)
            self.kits = Kits()
            self.generation += 1
            self.wake.notify()

    def configure(self, *, enabled=None, mode=None, attacks=None):
        with self.wake:
            if attacks is not None:
                if attacks not in ('auto', 'L', 'R'):
                    raise ValueError('Unknown direction')
                attacks = None if attacks == 'auto' else attacks
                if attacks != self.attacks:
                    # Positions remembered the other way round would mislead it.
                    self.attacks = attacks
                    self.generation += 1
            if mode is not None:
                if mode not in ('cnn', 'hybrid'):
                    raise ValueError('Unknown mode')
                if mode != self.mode:
                    self.route_version += 1
                self.mode = mode
            if enabled is not None:
                if self.enabled != bool(enabled):
                    self.route_version += 1
                self.enabled = bool(enabled)
            self.wake.notify()
        self._status()

    def lineup(self, players, teams, kits=None):
        squad = Squad(players)
        worn = [lab(kits[t]).tolist() for t in ('home', 'away')] if kits else None
        with self.wake:
            if worn != self.worn:
                # The sides may have changed places, so nothing remembered can be trusted.
                self.worn, self.kits = worn, Kits()
                self.squad = Squad(self.squad.entries)
                self.generation += 1
            squad.inherit(self.squad)
            self.squad, self.teams = squad, teams
            self.wake.notify()
        self._status()

    def status(self):
        with self.wake:
            return dict(type='status', state=self.state, detail=self.detail, enabled=self.enabled,
                        mode=self.mode, attacks=self.attacks or 'auto', device=self.device,
                        found=self.squad.found,
                        paused=self.clock.paused or self.stalled)

    def _status(self, state=None, detail=''):
        if state:
            self.state, self.detail = state, detail
        self.publish(self.status())

    # Everything below runs on the inference thread.
    def _load(self):
        from predict_acceleration import accelerate, choose_device
        os.chdir(BUNDLE)
        self.device = choose_device(self.device)
        cli.configure_runtime(self.device)
        self.tracker = portable_cnn.load_tracker(self.device)
        accelerate(self.tracker, self.device)
        self._warm()
        self.reads = ShirtReads()
        self._watch()

    def _watch(self):
        """Keep each visual forecast, which places Inkling replies in time."""
        observe = self.tracker.appearance.observe

        def watched(*args, **kwargs):
            value = observe(*args, **kwargs)
            self.visual.clear()
            self.visual.update(value[0])
            return value
        self.tracker.appearance.observe = watched
        combine = self.tracker.final.observe

        def weighted(source, when, players, direction, original, appearance, aligned, sightings):
            if self.direction.changed:
                return appearance   # the pending reply describes the previous orientation
            return combine(source, when, players, direction, original, appearance,
                           fade_reply(appearance, aligned, self.reply_weight), sightings)
        self.tracker.final.observe = weighted
        # Which kit is home normally comes from a scoreboard the model knows.
        swatches = self.tracker.measure.model.swatches
        read = swatches.observe

        def worn(*args, **kwargs):
            colours = self.worn
            return dict(layout='viewer', colors=colours, score=1.) if colours else read(*args, **kwargs)
        swatches.observe = worn

    def _connect(self):
        self._status('ready', 'Hybrid: connecting to Tinker')
        try:
            remote = Remote()
            self.tracker.inkling.template = remote.template
            self.remote = remote
            self._status('ready')
        except Exception as exc:
            traceback.print_exc()
            self.mode = 'cnn'
            self._status('ready', f'Hybrid unavailable, using CNN. {exc}')
        self.connecting = False

    def _clear_replies(self):
        for reply in self.pending:
            reply.future.cancel()
        self.pending, self.answer, self.reply_weight = [], None, 0.

    def _prepare(self, window, squad, mode):
        # Keep long-term CNN memory across ordinary broadcast cuts. Optical
        # flow and short-term identity matches cannot cross those boundaries.
        context = (window.shot, signature(squad.players), frozenset(squad.known),
                   mode, window.route_version)
        if context != self.context:
            self._clear_replies()
            self.tracker.inkling.reset()
            self.tracker.final.reset()
            if self.context is None or self.context[:3] != context[:3]:
                self.tracker.optical.last = None
            self.history.reset()
            self.context = context

    def _hybrid(self, window, squad):
        """Collect finished replies and return the newest that can still be used."""
        now, trouble = window.index/FPS, None
        who = signature(squad.players)
        for reply in list(self.pending):
            if not 0 <= now-reply.when < REPLY_AGE_S or reply.who != who:
                reply.future.cancel()
                self.pending.remove(reply)
                continue
            if not reply.done():
                continue
            self.pending.remove(reply)
            if not reply.text:
                trouble = reply.error
                self.retry = time.monotonic()+5
            elif self.answer is None or reply.when > self.answer.when:      # they can overtake each other
                self.answer = reply
        a = self.answer
        if a and (not 0 <= now-a.when < REPLY_AGE_S or a.who != who):
            a = self.answer = None
        self.reply_weight = reply_weight(now-a.when) if a else 0.
        return (Moved(a, self.visual) if a else None), trouble

    def _ask(self, window, slots, squad, teams, evidence):
        """Ask about this picture, unless it shows no players or enough is under way."""
        if evidence != 'current_frame' or len(self.pending) >= REQUESTS or time.monotonic() < self.retry:
            return
        reply = self.remote.ask(window, slots, squad.players, teams)
        reply.visual = dict(self.visual)
        self.pending.append(reply)

    def _warm(self):
        """Compile the GPU stages now, so the first match picture is not slow."""
        try:
            blank = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
            window = LiveWindow()
            window.append(blank)
            slots = video_slots(0, 0, FPS, recent_only=True)
            with window.active() as source:
                self.tracker.observe(source, source, slots, FPS, 0., Squad().players)
            self.tracker.measure.model.people.detect(blank, dict(pitch_to_image=np.eye(3)))
            crops = [np.zeros((96, 48, 3), np.uint8)]*16
            self.tracker.legibility(crops)
            from probe_shirt_numbers import read_crops
            read_crops(self.tracker.legibility, self.tracker.reader, crops)
        except Exception:
            traceback.print_exc()           # only costs a slower start
        self.tracker.reset()

    def _run(self):
        try:
            self._load()
        except Exception as exc:
            traceback.print_exc()
            self._status('failed', str(exc))
            return
        self._status('ready')
        generation = done = -1
        next_start = 0.
        while True:
            with self.wake:
                while not self.stopped:
                    # A shared tab sends nothing at all while its picture stands still.
                    stalled = self.arrived is not None and time.monotonic()-self.arrived > STALL_S
                    if stalled != self.stalled:
                        self.stalled = stalled
                        self._status()
                    fresh = self.clock.window.index >= 0 and (
                        generation != self.generation or self.clock.window.index > done)
                    wait = next_start-time.monotonic()
                    # A frozen picture may be a pause or a page left behind by its video.
                    moving = self.clock.still < HOLD_S
                    if self.enabled and fresh and moving and wait <= 0:
                        break
                    self.wake.wait(max(wait, .01) if wait > 0 else 1.)
                if self.stopped:
                    self._clear_replies()
                    return
                window, stamp = self.clock.window.snapshot(), self.clock.stamp
                window.route_version = self.route_version
                renew, generation = generation != self.generation, self.generation
                squad, kits, teams, mode = self.squad, self.kits, self.teams, self.mode
                side = {'L': -1, 'R': 1, None: None}[self.attacks]
            next_start = time.monotonic()+self.interval
            done = window.index
            try:
                self.direction.side = side
                if renew:
                    self.direction.reset()
                    self.tracker.reset()
                    self.context = None
                    self._clear_replies()
                row = self._observe(window, squad, teams, mode, kits)
            except Exception as exc:
                traceback.print_exc()
                # Tracker histories may be half updated. Start them again.
                self.tracker.reset()
                self.context = None
                self._clear_replies()
                self._status('ready', f'Prediction failed: {exc}')
                next_start = time.monotonic()+max(2., self.interval)
                continue
            if self.detail and not self.detail.startswith('Hybrid'):
                self._status('ready')
            with self.wake:
                current = (generation == self.generation and self.enabled and squad is self.squad
                           and window.route_version == self.route_version and window.shot == self.clock.window.shot)
            if current:
                self.publish(dict(row, type='positions', stamp=stamp))

    def _observe(self, window, squad, teams, mode, kits):
        started = time.perf_counter()
        players, known, slots_of = squad.players, squad.known, squad.slots
        self.reads.squad = squad
        reply = trouble = None
        if mode == 'hybrid' and self.remote is None:
            if not self.connecting:
                self.connecting = True
                threading.Thread(target=self._connect, daemon=True, name='connect').start()
            mode = 'cnn'                    # until the connection is ready
        frame = window.index
        self._prepare(window, squad, mode)
        slots = video_slots(frame, 0, FPS, recent_only=True)
        if mode == 'hybrid':
            reply, trouble = self._hybrid(window, squad)
        with window.active() as source, self.direction.active(self.tracker.measure, frame/FPS):
            result = self.tracker.observe(source, source, slots, FPS, frame/FPS, players,
                                          raw=reply, hybrid=reply is not None)
        if self.direction.changed:
            self._clear_replies()
            self.tracker.inkling.reset()
            self.tracker.final.reset()
            self.history.reset()
            reply = None
        source_kind = cli.visual_evidence(result)
        if mode == 'hybrid':
            self._ask(window, slots, squad, teams, source_kind)
        cli.checked(result['players'], lineup_ids(players))
        history = self.history if source_kind != 'no_pitch_detections' else None
        shown, people, area = evidence(self.tracker, players, result['players'], history,
                                      frame/FPS, result['home_attacks'], kits)
        for key, player in shown.items():
            slot = slots_of[key]
            player.update(known=key in known, slot=slot, keeper=players[slot].get('role') == 'GK')
        if not squad.complete and squad.read(frame/FPS, self.reads.hits, result['players']):
            self._status()
        used = reply is not None and not result.get('fallback')
        return dict(frame=frame, time_s=round(frame/FPS, 2), mode=mode, shot=window.shot,
                    reply_age=round(frame/FPS-self.answer.when, 1) if used else None,
                    reply_weight=round(self.reply_weight, 3) if used else 0.,
                    trouble=trouble,
                    latency_s=round(time.perf_counter()-started, 3),
                    visual_evidence=source_kind, home_attacks=result['home_attacks'],
                    direction_guess='R' if self.direction.raw == 1 else 'L',
                    direction_usable=self.direction.usable,
                    people=people, area=area, kits=kits.colours(),
                    players=shown)
