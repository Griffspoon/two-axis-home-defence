import unittest

from doorway.counting import Counter


def box(x, y=20):
    return (x, y, x+20, y+40)


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.counter = Counter(1.0)
        self.events = []

    def see(self, t, *boxes, baseline=False):
        visible, events = self.counter.update(boxes, t, round(t*1_000_000), baseline=baseline)
        self.events.extend(events)
        return visible

    def test_appearance_sustained_loss_and_return(self):
        self.see(0, baseline=True)
        self.see(.1, box(40))
        self.see(.2, box(42))
        self.see(.3, box(45))
        self.see(.4)
        self.see(.9)
        self.see(1.39)
        self.assertEqual([e.direction for e in self.events], ["ENTER"])
        self.see(1.41)
        self.see(1.6)
        self.see(1.7, box(70))
        self.see(1.8, box(72))
        self.assertEqual([(e.direction, e.timestamp_us) for e in self.events],
                         [("ENTER",100_000), ("EXIT",400_000), ("ENTER",1_700_000)])
        self.assertEqual([e.track_id for e in self.events], [1, 1, 2])
        self.assertEqual([e.transition_number for e in self.events], [1, 2, 1])

    def test_existing_person_movement_and_short_occlusion(self):
        self.see(0, box(10), baseline=True)
        self.see(.1, box(12))
        self.see(.2, box(100))
        self.see(.3)
        self.see(.7)
        self.see(.8, box(160))
        self.assertEqual(self.events, [])
        self.see(.9)
        self.see(1.4)
        self.see(1.91)
        self.assertEqual([e.direction for e in self.events], ["EXIT"])

    def test_single_frame_noise_duplicates_and_timer_restart(self):
        self.see(0)
        self.see(.1, box(30))
        self.see(.1, box(30))
        self.see(.2)
        self.see(.3, box(30))
        self.see(.4, box(32))
        self.see(.5)
        self.see(1.0, box(31))
        self.see(1.1)
        self.see(1.6)
        self.assertEqual([e.direction for e in self.events], ["ENTER"])
        self.see(2.11)
        self.assertEqual(self.events[-1].timestamp_us, 1_100_000)

    def test_one_person_can_leave_while_another_remains(self):
        self.see(0, box(10), box(70), baseline=True)
        self.see(.1, box(10), box(70))
        for t in [.2, .7, 1.21, 1.5]:
            visible = self.see(t, box(70))
        self.assertEqual([(e.direction, e.track_id) for e in self.events], [("EXIT", 1)])
        self.assertEqual([t.number for t in visible if t.confirmed], [2])

    def test_ambiguity_then_split_or_empty_view_creates_no_events(self):
        for separate in (True, False):
            with self.subTest(separate=separate):
                self.setUp()
                self.see(0, box(10), box(55), baseline=True)
                self.see(.1, box(15), box(50))
                self.see(.2, box(30), box(32))
                self.assertTrue(self.counter.uncertain)
                for t in [.5, 1, 1.5]:
                    self.see(t, box(31))
                self.assertTrue(self.counter.uncertain)
                if separate:
                    for t in [1.6, 1.8]:
                        self.see(t, box(15), box(55))
                else:
                    for t in [1.6, 2, 2.61]:
                        self.see(t)
                self.assertFalse(self.counter.uncertain)
                self.assertEqual(self.events, [])

    def test_invalid_delays(self):
        for bad in [0, -1, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                Counter(bad)

    def test_unrelated_one_frame_detections_cannot_confirm_each_other(self):
        self.see(0, baseline=True)
        self.see(.1, box(10))
        self.see(.2, box(100))
        self.see(.3)
        self.assertEqual(self.events, [])
