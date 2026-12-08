import unittest

from people import collect_people, external_email


class PeopleTest(unittest.TestCase):
    def test_internal_domain_label_and_subdomains_are_excluded(self):
        for email in ('a@abrisdc.kz', 'a@mail.ABRISDC.com', 'a@x.abrisdc.kz'):
            self.assertFalse(external_email(email))
        self.assertTrue(external_email('a@notabrisdc.kz'))

    def test_one_person_keeps_all_fields_and_event_history(self):
        events = [
            {'id': 'one', 'title': 'First', 'registrations': 2, 'contacts': [
                {'email': ' PERSON@EXAMPLE.COM ', 'name': 'Person', 'phone': '', 'company': 'One', 'job_title': '', 'country': 'KZ', 'registered_at': '2026-10-01T08:00:00Z', 'list_ids': [1]},
                {'email': 'inside@abrisdc.kz', 'name': 'Internal'}]},
            {'id': 'two', 'title': 'Second', 'registrations': 1, 'contacts': [
                {'email': 'person@example.com', 'name': 'Person', 'phone': '123', 'company': 'Two', 'job_title': 'Engineer', 'registered_at': '2026-11-01T08:00:00Z', 'list_ids': [2]}]},
            {'id': 'incomplete', 'title': 'Incomplete', 'registrations': None, 'contacts': [
                {'email': 'other@example.com'}]},
        ]
        people = collect_people(events)
        self.assertEqual(len(people), 1)
        self.assertEqual(people[0]['email'], 'person@example.com')
        self.assertEqual(people[0]['companies'], ['One', 'Two'])
        self.assertEqual(people[0]['phones'], ['123'])
        self.assertEqual([e['id'] for e in people[0]['events']], ['one', 'two'])
        visible = collect_people(events, include_internal=True)
        self.assertEqual(len(visible), 2)
        self.assertEqual(sum(p['internal'] for p in visible), 1)
        self.assertEqual(sum(len(p['events']) for p in visible), 3)


if __name__ == '__main__':
    unittest.main()
