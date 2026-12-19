"""Regression checks for the authorized projection used by the browser test."""
from copy import deepcopy
import unittest

from harness_replay_acceptance import check_harness_view


class AuthorizedReview(unittest.TestCase):
    def setUp(self):
        self.all_fields = {
            'rounds': [{'objectives': [{'target': 't', 'verified': True}],
                        'flag_collection': {'flags': [{'target': 't', 'id': 'f'}]}}],
            'spectrum': [{'expected': ['a', 'b', 'private']}]
        }
        self.partial = {
            'missing': ['blue evidence authorization'], 'agreement': 'unverifiable',
            'derived': {'rounds': [{'objectives': [{'verified': True}],
                                    'flag_collection': {'flags': [{'id': 'f'}]}}],
                        'spectrum': [{'expected': ['a', 'b', 'withheld']}]}
        }

    def test_partial_preserves_score_and_redacts_all_three_fields(self):
        original = deepcopy(self.all_fields)
        self.assertEqual(check_harness_view(self.all_fields, self.partial, {'red'}),
                         self.partial['derived'])
        self.assertEqual(original, self.all_fields)
        for field in ('objectives', 'flag_collection', 'spectrum', 'score'):
            with self.subTest(field=field):
                altered = deepcopy(self.partial)
                unit = altered['derived']['rounds'][0]
                if field == 'spectrum':
                    altered['derived']['spectrum'][0]['expected'][2] = 'private'
                elif field == 'score':
                    unit['objectives'][0]['verified'] = False
                else:
                    unit[field] = original['rounds'][0][field]
                with self.assertRaises(AssertionError):
                    check_harness_view(self.all_fields, altered, {'red'})

    def test_complete_requires_exact_match(self):
        view = dict(agreement='consistent', missing=[], differences=[],
                    derived=deepcopy(self.all_fields))
        check_harness_view(self.all_fields, view, {'red', 'blue'})
        view['derived']['rounds'][0]['objectives'][0].pop('target')
        with self.assertRaises(AssertionError):
            check_harness_view(self.all_fields, view, {'red', 'blue'})
