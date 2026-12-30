"""Clock, geometry and evidence checks. `--model` also replays the private demo clip."""
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace
import threading
import unittest

import cv2
import numpy as np
import torch

import espn
import live_engine as live

PROJECT = live.PROJECT
CLIP = PROJECT/'data/gar-pilot/raw/videos/valid/videos/valid/valid/clip_006728.mp4'
LINEUP = PROJECT/'runs/full/cnn-exit-history/full/demo/lineups.jsonl'
MODEL = '--model' in sys.argv and not sys.argv.remove('--model')


def picture(i):
    return np.full((720, 1280, 3), (i*7) % 200, np.uint8)


class ClockTest(unittest.TestCase):
    def test_live_jpeg_motion_matches_export(self):
        from live_server import HEADER, ingest
        clock = live.LiveClock()
        receiver = SimpleNamespace(frame=clock.push)
        reference = live.FrameWindow(live.FPS)
        rng = np.random.default_rng(5)
        for i in range(51):
            image = rng.integers(0, 256, (90, 160, 3), dtype=np.uint8)
            jpeg = cv2.imencode('.jpg', cv2.resize(image, live.SIZE))[1]
            ingest(receiver, HEADER.pack(i/live.FPS, i)+jpeg.tobytes())
            reference.append(cv2.imdecode(jpeg, cv2.IMREAD_COLOR))
            if i == 2:
                clock.window.snapshot()
        view = clock.window.snapshot()
        self.assertIsNone(view.motion[1].resized)
        self.assertIsNotNone(view.motion[6].resized)
        for first in (1, 2, 14):
            pairs = zip(view.frame_sequence(first, 50), reference.frame_sequence(first, 50), strict=True)
            for (i, actual, _), (j, expected, _) in pairs:
                self.assertEqual(i, j)
                self.assertTrue(np.array_equal(actual, expected))
        self.assertIs(view.picture(1), view.motion[1].resized)
        self.assertTrue(np.array_equal(view.picture(1), reference.motion[1]))
        self.assertTrue(np.array_equal(view.pixels([1, 2, 50]), reference.pixels([1, 2, 50])))
        self.assertTrue(np.array_equal(view.target_image(50), reference.target_image(50)))

    def test_motion_ownership_and_drops(self):
        clock = live.LiveClock()
        first = picture(7)
        clock.push(0, first)
        first.fill(0)
        clock.push(.1, picture(8))
        view = clock.window.snapshot()
        flow = list(view.frame_sequence(0, 2))
        self.assertIs(flow[0][1], flow[1][1])
        self.assertEqual(flow[0][1][0, 0, 0], 49)

    def test_cut_between_inference_ticks(self):
        clock = live.LiveClock()
        image = picture(0)
        clock.push(0, image)
        image[:100] = 255
        clock.push(.1, image)
        before = clock.window.snapshot()
        clock.push(.2, picture(20))
        clock.push(.3, picture(21))
        self.assertEqual((before.shot, clock.window.shot), (0, 1))

    def test_drops_keep_real_time(self):
        clock = live.LiveClock()
        for i in range(0, 90, 3):               # only every third frame arrives
            clock.push(5+i/30, picture(i))
        self.assertEqual(clock.window.index, 87)
        self.assertEqual(len(clock.window.small), clock.window.small.maxlen if clock.window.index >= 143 else 88)

    def test_faster_source_is_thinned(self):
        clock = live.LiveClock()
        for i in range(121):
            clock.push(i/60, picture(i))
        self.assertAlmostEqual(clock.window.index, 60, delta=1)

    def test_silence_and_still_pictures_stop_the_clock(self):
        clock = live.LiveClock()
        for i in range(30):
            clock.push(i/30, picture(i))
        clock.push(60., picture(31))
        self.assertLessEqual(clock.window.index, 31)
        for i in range(300):
            clock.push(60+(i+1)/30, picture(31))
        self.assertTrue(clock.paused)
        frozen = clock.window.index
        self.assertLess(frozen, 31+50)
        clock.push(70.1, picture(1))
        self.assertFalse(clock.paused)
        self.assertLessEqual(clock.window.index-frozen, 4)

    def test_resizes_and_ignores_old_frames(self):
        clock = live.LiveClock()
        clock.push(1, np.zeros((1080, 1920, 3), np.uint8))
        self.assertFalse(clock.push(.5, picture(1)))
        clock.push(1.1, np.full((360, 640, 3), 9, np.uint8))
        self.assertEqual(clock.window.full[-1].shape, (720, 1280, 3))

    def test_snapshot_does_not_move(self):
        clock = live.LiveClock()
        for i in range(200):
            clock.push(i/30, picture(i))
        view = clock.window.snapshot()
        index, last = view.index, view.full[-1]
        for i in range(200, 260):
            clock.push(i/30, picture(i))
        self.assertEqual(view.index, index)
        self.assertIs(view.full[-1], last)
        self.assertEqual(view.picture(index-143)[0, 0, 0], picture(index-143)[0, 0, 0])
        self.assertEqual(view.picture(0).shape, (360, 640, 3))


class EvidenceTest(unittest.TestCase):
    def test_shifted_kits_drive_colour_dots_and_matching(self):
        kits = live.Kits()
        scores = [.33, .25, .33, .4, .63, .87, .93, .93, .98]
        # The first detection is 11 m from its forecast. The old kit penalty
        # would have rejected it despite being at the centre of the away group.
        xy = [[11, 0]] + [[30, i] for i in range(8)]
        people = [dict(xy=pos, confidence=1-i*.05,
                       kit=[0]*3 + ([.3, .5, .5] if i < 4 else [.9, .5, .5]))
                  for i, pos in enumerate(xy)]
        raw = torch.tensor(scores + [0.]*15)
        tracker = SimpleNamespace(measure=SimpleNamespace(people=people[::-1], home=raw, camera=None),
                                  optical=SimpleNamespace(last=None))
        for _ in range(3):
            shown, dots, _ = live.evidence(tracker, [], {'away:7': [0, 0]}, kits=kits)
        self.assertEqual(shown['away:7']['seen'], 'near')
        self.assertEqual(dots[0]['shirt'], 'away:7')
        self.assertIsNone(dots[3]['shirt'])
        self.assertLessEqual(dots[3]['home'], .25)
        self.assertAlmostEqual(dots[4]['home'], .5)
        self.assertTrue(all(p['home'] >= .75 for p in dots[5:]))
        self.assertEqual([p['raw_home'] for p in dots], scores)
        self.assertEqual(set(kits.colours()), {'home', 'away'})
        self.assertNotEqual(kits.colours()['home'], kits.colours()['away'])
        self.assertTrue(torch.equal(raw, torch.tensor(scores + [0.]*15)))

    def test_kit_scale_requires_two_groups(self):
        kits = live.Kits()
        single = [.25, .29, .3, .3, .36, .37, .38, .4]
        for scores in ([], single, single+[.95], [.5]*12, [i/10 for i in range(11)]):
            self.assertEqual(kits.calibrate(scores), scores)
        people = [dict(xy=[0, 0])]*8 + [dict(xy=[65, 0])]*8
        self.assertEqual(kits.observe(people, single+[.95]*8+[0.]*8), single+[.95]*8)
        self.assertFalse(kits.centres)
        kits.calibrate(single+[.92]*4)
        self.assertTrue(all(h <= .25 for h in kits.calibrate(single)))
        self.assertEqual(len(kits.centres), 1)

    def test_area(self):
        self.assertEqual(live.visible_area(np.zeros((5, 3), np.float32)), [])
        lines = np.array([[1, 0, 0]]*5, np.float32)     # right half only
        self.assertEqual(sorted(live.visible_area(lines)), [[0, -34], [0, 34], [52.5, -34], [52.5, 34]])

    def test_status(self):
        people = [dict(xy=[0, 0], confidence=.9), dict(xy=[10, 0], confidence=.8), dict(xy=[20, 0], confidence=.7)]
        tracker = SimpleNamespace(measure=SimpleNamespace(people=people, home=torch.tensor([.9, .9, .1]), camera=None),
                                  optical=SimpleNamespace(last=(0, None, {}, [dict(player='home:1', xy=[0, 0])])))
        forecast = {'home:1': [0, 0], 'home:2': [1, 0], 'home:3': [11, 0], 'home:4': [20, 0], 'away:1': [21, 0]}
        shown, people, area = live.evidence(tracker, [], forecast)
        self.assertEqual({k: v['seen'] for k, v in shown.items()},
                         {'home:1': 'read', 'home:2': 'guess', 'home:3': 'near', 'home:4': 'guess', 'away:1': 'near'})
        self.assertEqual(shown['away:1'], dict(xy=[20, 0], model=[21, 0], seen='near'))
        self.assertEqual([p['shirt'] for p in people], ['home:1', 'home:3', 'away:1'])

    def test_distant_person_needs_a_read(self):
        far = lambda **k: [dict(dict(xy=[40, 0], home=.9), **k)]
        self.assertEqual(live.match_people({'home:1': [0, 0]}, far(), {}, set()), {})
        self.assertEqual(live.match_people({'home:1': [0, 0]}, far(), {'home:1': [40, 0]}, set()), {'home:1': 0})
        self.assertEqual(live.match_people({'away:1': [0, 0]}, far(), {}, set()), {})             # other kit
        self.assertEqual(live.match_people({'home:1': [0, 0]}, far(home=.5), {}, set()), {})      # referee
        self.assertEqual(live.match_people({'home:1': [0, 0]}, far(xy=[0, 34.8]), {}, set()), {})  # touchline
        crowd = [dict(xy=[x, 0], home=.95) for x in (30, 35, 40)]
        self.assertEqual(live.match_people({'home:1': [0, 0], 'home:2': [50, 0]}, crowd, {}, set()),
                         {'home:2': 2})

    def test_read_is_specific_to_person_and_frame(self):
        people = [dict(xy=[0, 0], confidence=.9)]
        hit = dict(player='home:1', xy=[0, 0], kind='track')
        tracker = SimpleNamespace(measure=SimpleNamespace(people=people, home=torch.tensor([.99]), camera=None),
                                  optical=SimpleNamespace(last=(4., None, {}, [hit])))
        def check(t):
            shown, _, _ = live.evidence(tracker, [], {'home:1': [2, 0]}, when=t)
            return shown['home:1']['seen']
        self.assertEqual(check(4), 'track')
        self.assertEqual(check(5), 'near')
        hit['xy'] = [20, 0]
        self.assertEqual(check(4), 'near')

    def test_velocity_keeps_crossing_teammates_distinct(self):
        history = live.Continuity()
        def crossing(when, a, b, direct):
            people = [dict(xy=[x, 0], home=.99, shirt=None) for x in sorted([a, b])]
            hits = {k:dict(xy=[x, 0]) for k,x in [('home:1', a),('home:2', b)]} if direct else {}
            forecast = {'home:1': [0, 0], 'home:2': [0, 0]}
            return live.associate(forecast, people, hits, set(), history, when, 'R')
        crossing(0, -5, 5, True)
        crossing(1, -1, 1, True)
        after = crossing(2, 3, -3, False)
        self.assertEqual([p['xy'][0] for p in after.values()], [3, -3])
        self.assertTrue(all(p['seen']=='near' for p in after.values()))

    def test_isolated_jump_and_recovery(self):
        history = live.Continuity()
        def guess(t, x, read=False, side='R'):
            people = [dict(xy=[x, 0], home=.9)] if read else []
            hits = {'home:1': dict(xy=[x, 0])} if read else {}
            return live.associate({'home:1': [x, 0]}, people, hits, set(), history, t, side)['home:1']
        guess(0, -32)
        jump = guess(3, 25)
        self.assertEqual((jump['xy'], jump['model'], jump['held']), ([-32, 0], [25, 0], True))
        self.assertEqual(guess(6, -27)['xy'], [-27, 0])
        self.assertTrue(guess(9, 25)['held'])
        self.assertEqual(guess(12, 26)['xy'], [26, 0])
        self.assertEqual(guess(13, -30, True)['xy'], [-30, 0])
        self.assertEqual(guess(14, 30, side='L')['xy'], [30, 0])
        self.assertEqual(guess(24, -30, side='L')['xy'], [-30, 0])

    def test_keeper_spike_correction_and_distant_read(self):
        history = live.Continuity()
        key = 'away:12'  # only the role identifies a keeper
        def step(t, x, detection=False, kind=None):
            people = [dict(xy=[x, 0], home=.1, shirt=None)] if detection else []
            hits = {key:dict(xy=[x, 0], kind=kind)} if kind else {}
            return live.associate({key: [x, 0]}, people, hits, {key}, history, t, 'R')[key]
        step(0, 40)
        spike = step(3, -20, True)
        self.assertEqual(spike['seen'], 'guess')
        self.assertEqual(spike['model'], [-20, 0])
        self.assertTrue(16 < spike['xy'][0] < 40)
        self.assertEqual(step(6, 41)['xy'], [41, 0])
        # Repeated evidence can carry the keeper through midfield.
        for t in (9, 12, 15):
            correction = step(t, -10)
        self.assertEqual(correction['xy'], [-10, 0])
        self.assertEqual(step(16, 48, True, 'shirt')['xy'], [48, 0])
        self.assertEqual(step(17, 0, True, 'track')['xy'], [0, 0])
        self.assertEqual(step(28, 45)['xy'], [45, 0])

    def test_assignment_is_optimal(self):
        from itertools import permutations
        rng = np.random.default_rng(1)
        for _ in range(50):
            cost = rng.normal(size=(4, 6))
            best = min(sum(cost[i, j] for i, j in enumerate(p)) for p in permutations(range(6), 4))
            got = live.assign(cost)
            self.assertEqual(len(set(got)), 4)
            self.assertAlmostEqual(cost[range(4), got].sum(), best)


class SquadTest(unittest.TestCase):
    def test_blank_and_partial(self):
        blank = live.Squad()
        live.lineup_ids(blank.players)
        self.assertEqual((blank.known, blank.complete), (set(), False))
        entries = [dict(e) for e in live.BLANK]
        entries[4].update(jersey=1, name='A', role='GK')
        entries[15].update(jersey=20)
        squad = live.Squad(entries)
        live.lineup_ids(squad.players)
        self.assertEqual(squad.known, {'home:1', 'away:20'})
        self.assertEqual(sum(p['role'] == 'GK' for p in squad.players if p['team'] == 'home'), 1)
        self.assertEqual(squad.slots['home:1'], 4)

    def test_numbers_are_learned_once_repeated(self):
        squad = live.Squad()
        forecast = {f"{p['team']}:{p['jersey']}": [i, 0] for i, p in enumerate(squad.players)}
        hit = [dict(player='home:23', xy=[5.2, 0])]
        for i in range(live.READS_NEEDED-1):
            self.assertFalse(squad.read(i*live.READ_GAP_S, hit, forecast))
            self.assertFalse(squad.read(i*live.READ_GAP_S+.1, hit, forecast))      # same glimpse
        self.assertTrue(squad.read(60, hit, forecast))
        self.assertEqual((squad.found, squad.known), ({5: 23}, {'home:23'}))
        live.lineup_ids(squad.players)
        self.assertFalse(squad.read(90, hit, {}))
        entries = [dict(e) for e in live.BLANK]
        entries[0]['jersey'] = 4
        edited = live.Squad(entries)
        edited.inherit(squad)
        self.assertEqual(edited.known, {'home:4', 'home:23'})
        entries[0]['jersey'] = 23               # typing a number that was read moves it
        edited = live.Squad(entries)
        edited.inherit(squad)
        self.assertEqual((edited.known, edited.found), ({'home:23'}, {}))
        live.lineup_ids(edited.players)
        squad.forget()
        self.assertEqual(squad.known, set())

    def test_kit_colour(self):
        kits = live.Kits()
        lab = (cv2.cvtColor(np.uint8([[[0, 128, 255]]]), cv2.COLOR_BGR2LAB)[0, 0]/255).tolist()
        kits.observe([dict(xy=[0, 0], kit=[0]*3+lab+[0]*3)]*10, [.95]*10)
        colour = kits.colours()
        self.assertEqual(list(colour), ['home'])
        self.assertLess(max(abs(int(colour['home'][i:i+2], 16)-v) for i, v in ((1, 255), (3, 128), (5, 0))), 8)


class HybridTest(unittest.TestCase):
    def test_fade_before_jersey_correction(self):
        visual, remote = {'a': [0, 4]}, {'a': [10, -4]}
        self.assertEqual(live.fade_reply(visual, remote, live.reply_weight(3)), remote)
        self.assertEqual(live.fade_reply(visual, remote, live.reply_weight(9)), {'a': [5, 0]})
        self.assertEqual(live.fade_reply(visual, remote, live.reply_weight(15)), visual)
        self.assertEqual(remote, {'a': [10, -4]})

    def test_cut_mode_and_roster_invalidate_pending(self):
        from concurrent.futures import Future
        engine, squad = live.Engine(lambda m: None), live.Squad()
        engine.tracker = SimpleNamespace(inkling=SimpleNamespace(reset=lambda: None),
                                         final=SimpleNamespace(reset=lambda: None), optical=SimpleNamespace(last=None))
        window = live.LiveWindow()
        engine._prepare(window, squad, 'hybrid')
        for change in ('cut', 'mode', 'roster'):
            pending = live.Reply(Future(), 0, squad.players)
            engine.pending = [pending]
            engine.answer = live.Reply(Future(), 0, squad.players)
            engine.history.when = 1.
            if change == 'cut':
                window.shot += 1
            elif change == 'mode':
                window.route_version += 1
            else:
                squad = live.Squad([dict(e, jersey=32) if i==1 else e for i,e in enumerate(live.BLANK)])
            engine._prepare(window, squad, 'hybrid')
            self.assertTrue(pending.future.cancelled())
            self.assertIsNone(engine.answer)
            self.assertIsNone(engine.history.when)

    def test_never_waits_and_drops_stale_replies(self):
        from concurrent.futures import Future
        engine, futures = live.Engine(lambda m: None, 'cpu'), []
        squad = live.Squad()

        def ask(window, slots, players, teams):
            futures.append(Future())
            reply = live.Reply(futures[-1], window.index/live.FPS, players)
            reply.visual = {}
            return reply
        engine.remote = SimpleNamespace(ask=ask)
        at = lambda s: SimpleNamespace(index=round(s*live.FPS))
        good = 'L 0 0 '+' '.join(['0']*44)
        use = lambda s: engine._hybrid(at(s), squad)
        ask = lambda s, seen='current_frame': engine._ask(at(s), [], squad, {}, seen)
        self.assertIsNone(use(0)[0])
        ask(0, 'no_pitch_detections')
        self.assertEqual(len(futures), 0)                       # nothing to ask about
        for s in (0, 3, 6, 9):
            ask(s)
        self.assertEqual(len(futures), live.REQUESTS)
        futures[1].set_result((good, 'stop'))
        self.assertIsNotNone(use(9)[0])
        futures[0].set_result((good, 'stop'))                   # overtaken, so ignored
        use(10)
        self.assertEqual(engine.answer.when, 3)
        self.assertIsNone(use(3+live.REPLY_AGE_S+1)[0])
        futures[2].set_result(('L 0', 'stop'))
        self.assertEqual(use(20)[1], 'incomplete reply')
        ask(20)
        self.assertEqual(len(futures), live.REQUESTS)           # waits before trying again


class EspnTest(unittest.TestCase):
    def summary(self, state):
        places = 'G RB LB LM CD-R CD-L AM-R RM F AM AM-L'.split()

        def team(side, colour):
            man = lambda n, **k: dict(dict(jersey=str(n), athlete=dict(displayName=f'P{n}'), formationPlace='0'), **k)
            roster = [man(i+1, starter=True, position=dict(abbreviation=p), formationPlace=str(i+1)) for i, p in enumerate(places)]
            roster[8].update(subbedOut=True)
            roster[1].update(plays=[dict(redCard=True)])
            roster += [man(20, subbedIn=True, subbedOut=True, subbedInFor=dict(jersey='9')),
                       man(21, subbedIn=True, subbedInFor=dict(jersey='20')), man(22)]
            return dict(homeAway=side, formation='4-2-3-1', team=dict(displayName=side), roster=roster[::-1],
                        uniform=dict(color=colour))
        return dict(header=dict(competitions=[dict(status=dict(type=dict(state=state)))]),
                    rosters=[team('home', 'ffffff'), team('away', '1040C0')])

    def test_lineup(self):
        now = espn.lineup(self.summary('in'))['teams']['home']['players']
        self.assertEqual([p['jersey'] for p in now], ['1', '2', '3', '4', '5', '6', '7', '8', '21', '10', '11'])
        self.assertEqual(' '.join(p['role'] for p in now), 'GK RB LB DM RCB LCB RW DM CF AM LW')
        self.assertEqual([p['jersey'] for p in now if p['off']], ['2'])
        done = espn.lineup(self.summary('post'))['teams']
        self.assertEqual([p['jersey'] for p in done['away']['players']], [str(n) for n in range(1, 12)])
        self.assertFalse(any(p['off'] for p in done['away']['players']))
        self.assertEqual(done['away']['kit'], '#1040c0')

    def test_missing_or_useless_details(self):
        early = self.summary('pre')
        early['rosters'][0]['roster'] = []
        self.assertIsNone(espn.lineup(early)['teams'])
        alike = self.summary('pre')
        alike['rosters'][1]['uniform']['color'] = 'f8f8ff'
        self.assertEqual(espn.lineup(alike)['teams']['home']['kit'], '')

    def test_kit_change_forgets_the_old_sides(self):
        engine = live.Engine(lambda m: None, 'cpu')
        blank = [dict(e) for e in live.BLANK]
        kits = dict(home='#ffffff', away='#1040c0')
        engine.lineup(blank, {}, kits)
        self.assertEqual(engine.generation, 1)
        engine.lineup(blank, {}, kits)
        self.assertEqual(engine.generation, 1)
        engine.lineup(blank, {}, dict(home=kits['away'], away=kits['home']))
        self.assertEqual(engine.generation, 2)
        with self.assertRaises(ValueError):
            engine.lineup(blank, {}, dict(home='red', away='#ffffff'))


class DirectionTest(unittest.TestCase):
    def test_override(self):
        import validate_pitch_direction as module
        real = module.cue_direction
        choice = live.Direction()
        measure = SimpleNamespace(people=[], home=torch.tensor([]))
        baseline = torch.tensor([1.])
        with choice.active(measure, 0.):
            free = module.cue_direction(baseline, [None])
            self.assertTrue(torch.equal(free, real(baseline, [None])))
            for side in (-1, 1):
                choice.side = side
                forced = module.cue_direction(baseline, [None])
                self.assertEqual((forced.item(), forced.shape, forced.dtype), (side, free.shape, free.dtype))
        self.assertIs(module.cue_direction, real)

    def test_direction_requires_sustained_open_play(self):
        right = [(-5, .9), (4, .1)]*5
        left = [(5, .9), (-4, .1)]*5
        choice = live.Direction()
        self.assertEqual(choice.observe(0, -1, []), -1)
        self.assertEqual(choice.observe(3, 1, right), 1)
        self.assertTrue(choice.changed)
        for t in range(6, 42, 3):
            self.assertEqual(choice.observe(t, -1, right), 1)
        for t in (42, 45, 48, 51):
            self.assertEqual(choice.observe(t, -1, []), 1)
        for t in (54, 57, 60, 63):
            self.assertEqual(choice.observe(t, -1, left), 1)
        self.assertEqual(choice.observe(66, -1, left), -1)
        self.assertTrue(choice.changed)
        self.assertEqual(choice.observe(69, 1, right), -1)
        self.assertFalse(choice.changed)
        choice.reset()
        self.assertEqual(choice.observe(0, 1, right), 1)

    def test_stale_direction_can_recover_and_bursts_cannot_flip_it(self):
        choice = live.Direction()
        choice.observe(0, 1, [(-5, .9), (5, .1)]*4)
        left = [(5, .9), (-5, .1)]*4
        for t in range(1, 11):
            self.assertEqual(choice.observe(t/10, -1, left), 1)
        for t in range(30, 54, 3):
            self.assertEqual(choice.observe(t, 1, left), 1)
        self.assertEqual(choice.observe(54, 1, left), -1)
        choice.side = 1
        self.assertEqual(choice.observe(57, -1, left), 1)

    def test_choice_clears_history_once(self):
        engine = live.Engine(lambda m: None, 'cpu')
        engine.configure(attacks='L')
        engine.configure(attacks='L')
        self.assertEqual((engine.attacks, engine.generation), ('L', 1))
        engine.configure(attacks='auto')
        self.assertEqual((engine.attacks, engine.generation), (None, 2))
        with self.assertRaises(ValueError):
            engine.configure(attacks='up')


class PromptTest(unittest.TestCase):
    def test_hybrid_prompt_from_memory(self):
        """Prompt building only. Nothing is sent."""
        import asyncio
        from unittest.mock import patch
        import full_inkling
        import inkling
        clock = live.LiveClock()
        for i in range(30*20):
            clock.push(i/30, picture(i))
        remote = live.Remote.__new__(live.Remote)
        remote.full_inkling, remote.renderer, remote.client = full_inkling, None, None
        remote.template = {'': [0, 0]}
        remote.loop = asyncio.new_event_loop()
        worker = threading.Thread(target=remote.loop.run_forever, daemon=True)
        worker.start()
        sent = []

        async def answer(client, renderer, chat):
            sent.append(chat)
            return 'R 10 -5 '+' '.join(['1']*44), 'stop'
        players = [dict(team=t, jersey=j) for t in ('home', 'away') for j in range(1, 12)]
        end = clock.window.index
        slots = live.video_slots(end, 0, live.FPS, recent_only=True)
        with patch.object(inkling, 'sample_answer', answer):
            reply = remote.ask(clock.window.snapshot(), slots, players, {})
            reply.future.result(5)
            self.assertTrue(reply.done())
        self.assertEqual(reply.when, end/live.FPS)
        reply.visual = {'home:1': [0, 0], 'away:1': [10, 0]}
        moved = live.Moved(reply, {'home:1': [4, 1], 'away:1': [16, 1]})
        self.assertTrue(moved)
        self.assertEqual(moved.split()[:4], ['R', '15', '-4', '1'])
        remote.loop.call_soon_threadsafe(remote.loop.stop)
        worker.join(5)
        remote.loop.close()
        parts = sent[0][0]['content']
        self.assertEqual([p['type'] for p in parts], ['text']+['image_url']*5)
        self.assertIn('in order: [15.', parts[0]['text'])
        self.assertIs(full_inkling.cv2, cv2)


class EngineTest(unittest.TestCase):
    """Threading rules, with a stand-in model."""
    def test_newest_frame_reset_and_recovery(self):
        rows, seen = [], []
        got = threading.Condition()

        def publish(m):
            with got:
                rows.append(m)
                got.notify_all()
        engine = live.Engine(publish, 'cpu', interval=.01)
        engine._load = lambda: setattr(engine, 'tracker', SimpleNamespace(reset=lambda: seen.append('reset')))
        fail = [True]

        def observe(window, squad, teams, mode, kits):
            if fail.pop() if fail else False:
                raise ValueError('boom')
            seen.append(window.index)
            return dict(frame=window.index)
        engine._observe = observe
        engine.start()
        with self.assertRaises(ValueError):
            engine.lineup([dict(team='home', jersey=1)], {})
        with self.assertRaises(ValueError):
            engine.lineup([dict(e, jersey=9) for e in live.BLANK], {})
        engine.lineup([dict(team=t, jersey=j) for t in ('home', 'away') for j in range(1, 12)], {})
        engine.configure(enabled=True)
        for i in range(40):
            engine.frame(i/30, picture(i), i)

        def wait(test):
            with got:
                self.assertTrue(got.wait_for(lambda: any(map(test, rows)), 10), rows)
        wait(lambda m: 'boom' in m.get('detail', ''))
        wait(lambda m: m['type'] == 'positions' and m['frame'] == 39 and m['stamp'] == 39)
        wait(lambda m: m['type'] == 'status' and m['paused'])       # the source went quiet
        engine.reset()
        engine.frame(100, picture(3), 7)
        wait(lambda m: m['type'] == 'positions' and m['frame'] == 0 and m['stamp'] == 7)
        engine.stop()
        engine.thread.join(5)
        self.assertFalse(engine.thread.is_alive())
        self.assertGreaterEqual(seen.count('reset'), 3)


@unittest.skipUnless(MODEL, 'pass --model')
class ModelTest(unittest.TestCase):
    def test_matches_file_pipeline(self):
        """Same clip through the live clock and through the export's own stream."""
        engine = live.Engine(print, 'auto')
        engine._load()
        schedule = {r['frame']: r['players'] for r in map(json.loads, LINEUP.read_text().splitlines())}

        def run(push, observe):
            cap, out = cv2.VideoCapture(str(CLIP)), {}
            for i in range(max(schedule)+1):
                image = cap.read()[1]
                push(i, image)
                if i in schedule:
                    out[i] = observe(schedule[i])
            return out
        clock = live.LiveClock()
        ours = run(lambda i, x: clock.push(i/30, x),
                   lambda p: engine._observe(clock.window.snapshot(), live.Squad(p), {}, 'cnn', live.Kits()))
        reference = live.portable_cnn.PositionPredictor.__new__(live.portable_cnn.PositionPredictor)
        reference.device, reference.tracker = engine.device, engine.tracker
        reference.reset(30)
        theirs = run(lambda i, x: reference.push(x) if i not in schedule else setattr(reference, 'hold', x),
                     lambda p: reference.push(reference.hold, p))
        for i, row in ours.items():
            gap = max(math.dist(p['model'], theirs[i]['players'][k]) for k, p in row['players'].items())
            kinds = [p['seen'] for p in row['players'].values()]
            print(i, 'max difference', round(gap, 4), 'm', {k: kinds.count(k) for k in set(kinds)},
                  len(row['people']), 'people', row['latency_s'], 's')
            self.assertLess(gap, .02)

        # Exercise the real hybrid fusion without sending any pictures. Advance
        # the last local frame and supply a synthetic six-second-old reply.
        from concurrent.futures import Future
        squad = live.Squad(schedule[max(schedule)])
        engine.remote = SimpleNamespace()
        engine.retry = math.inf
        engine.tracker.inkling.template = json.loads((PROJECT/'runs/full/inkling/setup.json').read_bytes())['template']
        engine._prepare(clock.window, squad, 'hybrid')
        reply = live.Reply(Future(), clock.window.index/live.FPS, squad.players)
        reply.future.set_result(('R 0 0 '+' '.join(['0']*44), 'stop'))
        reply.visual = dict(engine.visual)
        engine.pending.append(reply)
        for _ in range(6*live.FPS):
            clock.window.repeat()
        result = engine._observe(clock.window.snapshot(), squad, {}, 'hybrid', live.Kits())
        self.assertEqual((result['reply_age'], result['reply_weight']), (6., .75))
        self.assertEqual(len(result['players']), 22)
        json.dumps(result, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
