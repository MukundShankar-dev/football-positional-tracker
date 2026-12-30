"""Offline checks for the Live Pitch recording and review tools."""
import io
import json
import unittest

import aiohttp

if __package__:
    from .record import listen
    from .review import summarize
else:
    from record import listen
    from review import summarize


def update(t, moving=0, seen='near'):
    players = {}
    for i in range(22):
        team = 'away' if i>=11 else 'home'
        players[f'{team}:{i%11+1}'] = dict(slot=i, known=True, xy=[moving if i==0 else 0,0],
            model=[0,0], seen=seen if i==0 else 'guess', name='omitted')
    return dict(type='positions', mode='cnn', time_s=t, stamp=t*1000, recv=t+.25,
                players=players, people=[], latency_s=.2, visual_evidence='current_frame',
                home_attacks='R', raw='omitted')


class TestRecorder(unittest.IsolatedAsyncioTestCase):
    async def test_read_only(self):
        class Source:
            def __init__(self):
                self.rows = iter([dict(type='status', state='ready', mode='cnn',detail='omitted'),
                                  dict(update(1), people=[dict(home=.05, raw_home=.31, kit='omitted')]),
                                  update(2,24)])
            async def receive(self):
                d = next(self.rows,None)
                kind = aiohttp.WSMsgType.TEXT if d else aiohttp.WSMsgType.CLOSED
                return aiohttp.WSMessage(kind,json.dumps(d),'')
        stream = io.StringIO()
        self.assertEqual(await listen(Source(),stream,10,10),2)
        self.assertNotIn('omitted',stream.getvalue())
        rows = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(len(rows),3)
        self.assertEqual(rows[1]['people'], [dict(home=.05, raw_home=.31)])
        self.assertTrue(all('recv' in d for d in rows))

    def test_cap_near_only(self):
        r,flags = summarize([update(1),update(2,24),update(3,24,'read')])
        self.assertEqual(r['near_over_15m'],1)
        self.assertEqual(flags[0]['capped_mps'],0)
        self.assertEqual(flags[1]['capped_mps'],24)
        self.assertEqual(r['movement_mps']['raw']['n'],44)

    def test_gaps_and_resets(self):
        for middle in [dict(type='status',paused=True),dict(update(2),visual_evidence='no_pitch_detections'),
                       dict(update(2),home_attacks='L'),dict(update(2),shot=1),
                       dict(update(2),mode='hybrid',reply_age=3)]:
            r,_ = summarize([update(1),middle,update(3)])
            self.assertEqual(r['movement_mps']['matched']['n'],0)
        for t in [1,0,10]:
            r,_ = summarize([update(1),update(t)])
            self.assertEqual(r['movement_mps']['matched']['n'],0)

    def test_waiting_is_separate(self):
        r,_ = summarize([dict(update(1),mode='hybrid',reply_age=None),
                         dict(update(2),mode='hybrid',reply_age=5)])
        self.assertEqual(r['inference_s']['hybrid']['n'],1)
        self.assertEqual(r['inference_s']['hybrid_waiting']['n'],1)
        self.assertEqual(r['reply_age_s']['median'],5)

    def test_roster(self):
        d = update(1)
        del d['players']['home:1']
        with self.assertRaises(ValueError):
            summarize([d])

    def test_direction_and_keeper_diagnostics(self):
        rows = [dict(update(t), direction_guess=side, direction_usable=True)
                for t,side in enumerate(['R','L','R'])]
        rows[1]['players']['home:1'].update(seen='guess', adjusted=True, keeper=True)
        summary,_ = summarize(rows)
        self.assertEqual(summary['direction'], dict(raw_changes=2, selected_changes=0,
                                                   usable_views=3, overridden=1))
        self.assertEqual(summary['current_detections']['adjusted_keepers'], 1)


if __name__=='__main__':
    unittest.main()
