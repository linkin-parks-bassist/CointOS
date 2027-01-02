import unittest

from cointos_scheduler import scheduler


class BoundedWait(unittest.TestCase):
    def _run(self, contenders, *, slots, max_wait_seconds, slice_seconds=1.0):
        wait_since = {item['id']: 0.0 for item in contenders}
        counts = {item['id']: 0 for item in contenders}
        last = {item['id']: 0.0 for item in contenders}
        max_gap = {item['id']: 0.0 for item in contenders}
        holder = since = None
        selected_at = []
        for slot in range(slots):
            now = (slot + 1) * slice_seconds
            selected = scheduler.pick(
                contenders, now, slice_seconds, holder, since or 0,
                wait_since=wait_since, max_wait_seconds=max_wait_seconds,
            )
            selected_at.append(selected)
            counts[selected] += 1
            max_gap[selected] = max(max_gap[selected], now - last[selected])
            last[selected] = now
            wait_since[selected] = now
            if selected != holder:
                holder, since = selected, now
        return counts, max_gap, selected_at

    def test_heavy_critical_work_cannot_starve_normal_contenders_beyond_max_wait(self):
        contenders = [
            {'id': 'critical', 'owner': 'critical', 'priority': 1_000_000_000},
            *[{'id': f'normal-{index}', 'owner': f'normal-{index}', 'priority': 2}
              for index in range(3)],
        ]
        counts, max_gap, _ = self._run(
            contenders, slots=3600, max_wait_seconds=60.0,
        )
        for index in range(3):
            self.assertGreaterEqual(counts[f'normal-{index}'], 59)
            # A simultaneous overdue group is dispatched one slice each.
            self.assertLessEqual(max_gap[f'normal-{index}'], 62.0)
        # The deadline preserves the weighted lottery outside the reserved slices.
        self.assertGreater(counts['critical'] / 3600, 0.94)

    def test_critical_event_still_wins_every_lottery_slice_before_any_deadline(self):
        critical = {'id': 'critical', 'owner': 'critical', 'priority': 1_000_000_000}
        normal = {'id': 'normal', 'owner': 'normal', 'priority': 2}
        wait_since = {'critical': 0.0, 'normal': 0.0}
        holder = since = None
        for slot in range(59):
            now = (slot + 1) * 1.0
            selected = scheduler.pick(
                [critical, normal], now, 1.0, holder, since or 0,
                wait_since=wait_since, max_wait_seconds=60.0,
            )
            self.assertEqual(selected, 'critical')
            wait_since[selected] = now
            if selected != holder:
                holder, since = selected, now

        # A newly delivered critical event takes the next slice from a waiting
        # normal job without waiting for that normal job's deadline.
        incoming = {'id': 'incoming', 'owner': 'incoming', 'priority': 1_000_000_000}
        wait_since = {'normal': 0.0, 'incoming': 59.9}
        selected = scheduler.pick(
            [normal, incoming], 60.0, 1.0, None, 0,
            wait_since=wait_since, max_wait_seconds=120.0,
        )
        self.assertEqual(selected, 'incoming')

    def test_overdue_contenders_are_served_oldest_first_and_then_reset(self):
        contenders = [
            {'id': 'heavy', 'owner': 'heavy', 'priority': 1_000_000_000},
            {'id': 'older', 'owner': 'older', 'priority': 2},
            {'id': 'newer', 'owner': 'newer', 'priority': 2},
        ]
        wait_since = {'heavy': 90.0, 'older': 0.0, 'newer': 10.0}
        first = scheduler.pick(contenders, 100.0, 1.0, wait_since=wait_since,
                               max_wait_seconds=60.0)
        self.assertEqual(first, 'older')
        wait_since['older'] = 100.0
        second = scheduler.pick(contenders, 101.0, 1.0, wait_since=wait_since,
                                max_wait_seconds=60.0)
        self.assertEqual(second, 'newer')
        wait_since['newer'] = 101.0
        third = scheduler.pick(contenders, 102.0, 1.0, wait_since=wait_since,
                               max_wait_seconds=60.0)
        self.assertNotIn(third, {'older', 'newer'})
        self.assertEqual(scheduler.pick(contenders, 159.0, 1.0, wait_since=wait_since,
                                        max_wait_seconds=60.0), 'heavy')
        wait_since['heavy'] = 159.0
        self.assertEqual(scheduler.pick(contenders, 160.0, 1.0, wait_since=wait_since,
                                        max_wait_seconds=60.0), 'older')
        wait_since['older'] = 160.0
        self.assertEqual(scheduler.pick(contenders, 161.0, 1.0, wait_since=wait_since,
                                        max_wait_seconds=60.0), 'newer')

    def test_paused_contenders_do_not_become_overdue_and_invalid_wait_is_rejected(self):
        contenders = [
            {'id': 'heavy', 'owner': 'heavy', 'priority': 2},
            {'id': 'paused', 'owner': 'paused', 'priority': 2, 'paused': True},
        ]
        wait_since = {'heavy': 200.0, 'paused': 0.0}
        self.assertEqual(scheduler.pick(contenders, 201.0, 1.0, wait_since=wait_since,
                                        max_wait_seconds=60.0), 'heavy')
        self.assertEqual(scheduler.pick(contenders, 201.0, 1.0,
                                        max_wait_seconds=60.0), 'heavy')
        for bad in (0, -1, True, float('inf'), float('nan')):
            with self.assertRaises(ValueError):
                scheduler.pick(contenders, 1.0, 1.0, max_wait_seconds=bad)


if __name__ == '__main__':
    unittest.main()
