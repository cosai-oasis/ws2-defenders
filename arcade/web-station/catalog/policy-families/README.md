# Synthetic policy catalog

This catalog contains 42 fictional policy decisions. Easy, Medium and Hard each have 12 primary items and 2 reserves. The labels describe reading complexity. The UTF-8 Chinese clauses and questions are intentional inputs. Preserve the original bytes when testing this version.

`catalog.json` supplies each prompt and evidence span. `selection-lock.json` binds the sources and ordered membership. Its five input labels are neutral aliases for provenance digests. Private answer material is excluded. `semantic-dispositions.json` explains which decisions are distinct. Each family can be checked against both registered guards using the test below.

From `arcade/` run `python -B -m unittest discover -s web-station/tests -p test_family_catalog.py`. The 84 combinations are synthetic replay checks. They do not supply live model measurements.
